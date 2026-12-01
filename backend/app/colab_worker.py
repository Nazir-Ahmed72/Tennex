"""The Colab side of colab mode: pick up jobs from the Drive exchange folder and process them.

Runs on Google Colab (scripts/colab_worker.py, started from notebooks/colab_runner.ipynb). It
never connects to the PC or the database: it only reads and writes files in the exchange folder
(format and rules: app/exchange.py). The PC's sync agent (app/sync_agent.py) does the rest.

The loop:
    1. Look for a job folder with a job.json that is not done, not cancelled and not being
       worked on by another live Colab session. Oldest first.
    2. Wait until the video has fully synced (its size equals video_size in job.json).
    3. Write claimed.json, then run the normal pipeline (orchestrator.run_match) with DATA_DIR
       set to the job folder, so all results land in jobs/match_<id>/data/tracks/<id>/.
       progress.json is rewritten as the stages advance, and at least once a minute
       (heartbeat) so the PC and a later Colab session can see this session is alive.
    4. Write done.json: ok with the list of result files and sizes, or the error.
    5. Go back to 1. Stop the cell to stop the loop.

If Colab disconnects, run the notebook again: the job's claim is taken over once its heartbeat
is older than CLAIM_STALE_AFTER, and the pipeline resumes from the chunks already on Drive.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from app import exchange
from app.config import REPO_ROOT, Settings, load_settings
from app.contracts.manifest import StageName
from app.pipeline.failures import describe_failure

logger = logging.getLogger(__name__)

POLL_INTERVAL_S = 30  # how often an idle loop looks for new jobs
PROGRESS_WRITE_INTERVAL_S = 15  # progress.json is not rewritten more often than this
HEARTBEAT_INTERVAL_S = 60  # ... but at least this often while a job runs
# A claim whose heartbeat is older than this belongs to a session that has died.
CLAIM_STALE_AFTER = timedelta(minutes=5)

Runner = Callable[..., object]  # the signature of app.pipeline.orchestrator.run_match


class JobCancelled(Exception):
    """The PC wrote `cancel` into the job folder (the job is no longer wanted)."""


def new_session_id() -> str:
    return f"colab-{uuid4().hex[:8]}"


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- choosing a job


def _taken_by_other_session(folder: Path, ticket: exchange.JobTicket, session: str) -> bool:
    """True when another Colab session is working on this job and is still alive."""
    claim = exchange.read_json(folder / exchange.CLAIM_NAME, exchange.Claim)
    if claim is None or claim.job_id != ticket.job_id or claim.session == session:
        return False
    progress = exchange.read_json(folder / exchange.PROGRESS_NAME, exchange.Progress)
    last_sign_of_life = progress.updated_at if progress and progress.job_id == ticket.job_id else claim.claimed_at
    return _now() - last_sign_of_life < CLAIM_STALE_AFTER


def pending_jobs(exchange_dir: Path, session: str) -> list[tuple[Path, exchange.JobTicket]]:
    """Jobs this session may work on, oldest first."""
    found = []
    for folder in exchange.job_folders(exchange_dir):
        ticket = exchange.read_json(folder / exchange.TICKET_NAME, exchange.JobTicket)
        if ticket is None or (folder / exchange.CANCEL_NAME).exists():
            continue
        done = exchange.read_json(folder / exchange.DONE_NAME, exchange.Done)
        if done is not None and done.job_id == ticket.job_id:
            continue
        if _taken_by_other_session(folder, ticket, session):
            continue
        found.append((folder, ticket))
    return sorted(found, key=lambda item: item[1].created_at)


def video_ready(exchange_dir: Path, ticket: exchange.JobTicket) -> bool:
    """Google Drive may still be copying the video; only start once it is complete."""
    path = exchange.job_video_path(exchange_dir, ticket.match_id)
    return path.is_file() and path.stat().st_size == ticket.video_size


# ---------------------------------------------------------------- progress and heartbeat


class ProgressFile:
    """on_progress callback for run_match: rewrites progress.json and checks for `cancel`."""

    def __init__(self, exchange_dir: Path, ticket: exchange.JobTicket, session: str):
        self._exchange_dir, self._ticket, self._session = exchange_dir, ticket, session
        self._path = exchange.job_dir(exchange_dir, ticket.match_id) / exchange.PROGRESS_NAME
        self._lock = threading.Lock()
        self._last_write = 0.0
        self.stage: str = StageName.FRAMES.value
        self.progress = 0.0

    def __call__(self, stage: StageName, progress: float) -> None:
        if exchange.cancel_requested(self._exchange_dir, self._ticket.match_id):
            raise JobCancelled()
        new_stage = stage.value != self.stage
        self.stage, self.progress = stage.value, progress
        if new_stage or time.monotonic() - self._last_write >= PROGRESS_WRITE_INTERVAL_S:
            self.write()

    def write(self) -> None:
        with self._lock:
            exchange.write_json(self._path, exchange.Progress(
                job_id=self._ticket.job_id, session=self._session, stage=self.stage,
                progress=round(min(max(self.progress, 0.0), 1.0), 4)))
            self._last_write = time.monotonic()


class Heartbeat:
    """Rewrites progress.json every HEARTBEAT_INTERVAL_S while a long stage runs."""

    def __init__(self, progress: ProgressFile, interval_s: float = HEARTBEAT_INTERVAL_S):
        self._progress, self._interval = progress, interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tennex-heartbeat", daemon=True)

    def __enter__(self) -> Heartbeat:
        self._thread.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.wait(self._interval):
            try:
                self._progress.write()
            except OSError:
                logger.warning("Could not write the heartbeat; trying again")


# ---------------------------------------------------------------- processing one job


def job_settings(exchange_dir: Path, match_id: int) -> Settings:
    """Settings for one job: data, logs and models all inside the exchange folder on Drive."""
    return load_settings(env={
        "DATA_DIR": str(exchange.job_data_dir(exchange_dir, match_id)),
        "MODELS_DIR": str(exchange_dir / exchange.MODELS_DIR),
        "LOG_DIR": str(exchange.job_dir(exchange_dir, match_id) / "logs"),
        "DEVICE": os.environ.get("DEVICE", "auto"),
        "LOG_LEVEL": os.environ.get("LOG_LEVEL", "INFO"),
    }, root=REPO_ROOT)


def process_job(exchange_dir: Path, ticket: exchange.JobTicket, session: str,
                runner: Runner | None = None) -> exchange.Done:
    """Claim the job, run the pipeline, write done.json. Never raises for a pipeline failure."""
    if runner is None:
        from app.pipeline.orchestrator import run_match as runner
    folder = exchange.job_dir(exchange_dir, ticket.match_id)
    exchange.write_json(folder / exchange.CLAIM_NAME, exchange.Claim(job_id=ticket.job_id, session=session))
    progress = ProgressFile(exchange_dir, ticket, session)
    progress.write()
    settings = job_settings(exchange_dir, ticket.match_id)
    logger.info("Match %s (job %s): processing", ticket.match_id, ticket.job_id)
    try:
        with Heartbeat(progress):
            runner(settings, ticket.match_id, progress,
                   video=exchange.job_video_path(exchange_dir, ticket.match_id), best_of=ticket.best_of)
        files = exchange.list_result_files(exchange.job_results_dir(exchange_dir, ticket.match_id))
        done = exchange.Done(job_id=ticket.job_id, ok=True, files=files)
        logger.info("Match %s: finished, %d result files", ticket.match_id, len(files))
    except JobCancelled:
        done = exchange.Done(job_id=ticket.job_id, ok=False, cancelled=True, error="Cancelled from the PC")
        logger.info("Match %s: cancelled from the PC", ticket.match_id)
    except Exception as exc:  # recorded for the owner (FR17.16); Ctrl+C still stops the loop
        stage = getattr(exc, "stage", None) or progress.stage
        done = exchange.Done(job_id=ticket.job_id, ok=False, error=describe_failure(exc, stage),
                             stage=getattr(stage, "value", stage))
        logger.exception("Match %s failed", ticket.match_id)
    exchange.write_json(folder / exchange.DONE_NAME, done)
    return done


# ---------------------------------------------------------------- the loop


def run_once(exchange_dir: Path, session: str, runner: Runner | None = None) -> exchange.Done | None:
    """Process the oldest ready job, if any. Returns its result, or None when nothing was ready."""
    for _folder, ticket in pending_jobs(exchange_dir, session):
        if not video_ready(exchange_dir, ticket):
            logger.info("Match %s: waiting for the video to finish syncing to Drive", ticket.match_id)
            continue
        return process_job(exchange_dir, ticket, session, runner)
    return None


def run_forever(exchange_dir: Path, session: str | None = None, poll_s: float = POLL_INTERVAL_S,
                runner: Runner | None = None, max_jobs: int | None = None) -> int:
    """Keep processing jobs until the cell is stopped (or max_jobs are done). Returns the count."""
    session = session or new_session_id()
    logger.info("Colab worker %s watching %s", session, exchange.jobs_root(exchange_dir))
    processed = 0
    while max_jobs is None or processed < max_jobs:
        if run_once(exchange_dir, session, runner) is not None:
            processed += 1
            continue  # look for the next job straight away
        time.sleep(poll_s)
    return processed
