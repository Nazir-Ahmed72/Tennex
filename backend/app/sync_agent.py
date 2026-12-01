"""The PC side of colab mode: a background task in the API that talks to Colab through Drive.

It runs inside the API process every few seconds, whenever EXCHANGE_DIR is set (also in local
mode, so a match that was already sent to Colab still finishes after you switch back). It is the
ONLY part of the PC that reads or writes the exchange folder (format: app/exchange.py), and the
only part that writes Colab results into the database. Colab itself never touches the database.

One round (sync_once) does, for every job that runs on Colab:

    stage colab_sending    copy the video into jobs/match_<id>/ and write job.json
                           -> stage colab_waiting
    claimed/progress.json  copy Colab's stage and progress into the jobs and matches tables
    done.json, failed      mark the job and the match failed with Colab's error message
    done.json, ok          wait until every result file has synced (sizes in done.json),
                           then import them exactly like scripts/import_tracks.py, mark the
                           job done and delete the job folder from Drive
then tidies folders that are no longer needed, and starts the next queued job.
"""

from __future__ import annotations

import logging
import shutil
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app import exchange
from app.config import Settings
from app.db.models import Job, JobRunner, JobStatus, Match, MatchStatus
from app.importer import DUPLICATE_EVENTS_MESSAGE, TrackImportError, import_folder
from app.jobs import ACTIVE_JOB_STATUSES, fail_job, start_worker_if_idle
from app.runners import colab

logger = logging.getLogger(__name__)

SYNC_INTERVAL_S = 5.0
# Results listed in done.json must reach this PC within this time, or the job fails with a
# message (a large match can take a while for Google Drive to download).
RESULTS_SYNC_TIMEOUT = timedelta(hours=2)
COLAB_FAILED_MESSAGE = "Colab stopped without an error message"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------- one Colab job


def send_job(settings: Settings, db: Session, job: Job, match: Match) -> None:
    """Put the video and job.json into the exchange folder (stage colab_sending -> colab_waiting).

    The folder of an earlier attempt is reused: its status files are cleared, its data is kept,
    so Colab resumes from the chunks it already finished. job.json is written last.
    """
    exchange_dir = settings.exchange_dir
    local_video = settings.data_dir / match.video_path if match.video_path else None
    if local_video is None or not local_video.is_file():
        fail_job(db, job, "The match video is missing on this PC, so it cannot be sent to Colab")
        return
    folder = exchange.job_dir(exchange_dir, match.id)
    exchange.clear_attempt(folder)
    target = exchange.job_video_path(exchange_dir, match.id)
    size = local_video.stat().st_size
    if not target.is_file() or target.stat().st_size != size:
        logger.info("Match %s: copying the video to %s", match.id, target)
        exchange.copy_file_atomic(local_video, target)
    ticket = exchange.JobTicket(match_id=match.id, job_id=job.id, best_of=match.best_of, video_size=size)
    exchange.write_json(folder / exchange.TICKET_NAME, ticket)
    job.stage = colab.STAGE_WAITING
    logger.info("Match %s: sent to Colab (job %s)", match.id, job.id)


def _set_progress(job: Job, match: Match, stage: str, progress: float) -> None:
    job.stage, job.progress = stage, round(min(max(progress, 0.0), 1.0), 4)
    match.progress = job.progress


def receive_results(settings: Settings, db: Session, job: Job, match: Match, done: exchange.Done) -> None:
    """Colab finished well: import its results once they have all synced to this PC."""
    results = exchange.job_results_dir(settings.exchange_dir, match.id)
    missing = exchange.missing_result_files(results, done.files)
    if not done.files or missing:
        if _now() - _aware(done.finished_at) > RESULTS_SYNC_TIMEOUT:
            fail_job(db, job, f"Colab finished, but {len(missing)} result file(s) never arrived from Google Drive")
        else:
            _set_progress(job, match, colab.STAGE_RECEIVING, 1.0)
        return
    try:
        summary = import_folder(settings, db, match, results)
    except (TrackImportError, ValueError, OSError) as exc:  # files that break the contracts
        db.rollback()
        fail_job(db, db.get(Job, job.id), f"The Colab results could not be imported: {exc}")
        return
    job.status, job.progress, job.finished_at, job.error = JobStatus.DONE.value, 1.0, _now(), None
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        fail_job(db, db.get(Job, job.id), DUPLICATE_EVENTS_MESSAGE)
        return
    logger.info("Match %s: Colab results imported (%d events, %d score states)",
                match.id, summary.events, summary.states)
    # The PC now has its own copy of everything; free the space on Drive.
    shutil.rmtree(exchange.job_dir(settings.exchange_dir, match.id), ignore_errors=True)


def sync_job(settings: Settings, db: Session, job: Job) -> None:
    """Move one running Colab job forward by one step. The caller commits."""
    match = db.get(Match, job.match_id)
    if match is None:
        return
    folder = exchange.job_dir(settings.exchange_dir, match.id)
    ticket = exchange.read_json(folder / exchange.TICKET_NAME, exchange.JobTicket)
    if job.stage == colab.STAGE_SENDING or ticket is None or ticket.job_id != job.id:
        send_job(settings, db, job, match)
        return

    done = exchange.read_json(folder / exchange.DONE_NAME, exchange.Done)
    if done is not None and done.job_id == job.id:
        if done.ok:
            receive_results(settings, db, job, match, done)
        else:
            fail_job(db, job, done.error or COLAB_FAILED_MESSAGE)
        return

    progress = exchange.read_json(folder / exchange.PROGRESS_NAME, exchange.Progress)
    if progress is not None and progress.job_id == job.id:
        _set_progress(job, match, progress.stage, progress.progress)


# ---------------------------------------------------------------- tidying


def _will_run_on_colab(settings: Settings, job: Job) -> bool:
    """A job without a runner yet (queued) goes wherever PROCESSING_MODE says when it starts."""
    return (job.runner or settings.processing_mode) == JobRunner.COLAB.value


def _folder_still_needed(settings: Settings, db: Session, match_id: int) -> bool:
    """A job folder is kept while the match has a Colab job queued or running, and after a Colab
    failure (a retry resumes from the chunks in it). Everything else can go."""
    match = db.get(Match, match_id)
    if match is None:
        return False
    latest = db.scalar(select(Job).where(Job.match_id == match_id).order_by(Job.id.desc()))
    if latest is None or not _will_run_on_colab(settings, latest):
        return False
    if latest.status in ACTIVE_JOB_STATUSES:
        return True
    return latest.status == JobStatus.FAILED.value and match.status == MatchStatus.FAILED.value


def tidy_folders(settings: Settings, db: Session) -> None:
    """Remove job folders of deleted, finished or moved matches. A folder Colab may still be
    writing to (claimed, no done.json) is first asked to stop and removed on a later round."""
    for folder in exchange.job_folders(settings.exchange_dir):
        match_id = exchange.match_id_of(folder)
        if _folder_still_needed(settings, db, match_id):
            continue
        claimed = (folder / exchange.CLAIM_NAME).exists()
        finished = (folder / exchange.DONE_NAME).exists()
        if claimed and not finished:
            exchange.request_cancel(settings.exchange_dir, match_id)
            continue
        logger.info("Removing exchange folder %s (no longer needed)", folder)
        shutil.rmtree(folder, ignore_errors=True)


# ---------------------------------------------------------------- the round and the thread


def sync_once(settings: Settings, factory: sessionmaker[Session]) -> None:
    """One round: move every Colab job forward, tidy up, start the next queued job."""
    if settings.exchange_dir is None or colab.unavailable_reason(settings) is not None:
        return  # Drive is not there (yet); jobs simply wait for the next round
    with factory() as db:
        running = db.scalars(select(Job).where(Job.status == JobStatus.RUNNING.value,
                                               Job.runner == JobRunner.COLAB.value)).all()
        for job in running:
            try:
                sync_job(settings, db, job)
                db.commit()
            except Exception:  # one broken job must not stop the others
                db.rollback()
                logger.exception("Sync of Colab job %s failed; trying again next round", job.id)
        tidy_folders(settings, db)
        start_worker_if_idle(settings, db)


class SyncAgent:
    """Runs sync_once every SYNC_INTERVAL_S seconds in a background thread of the API."""

    def __init__(self, settings: Settings, factory: sessionmaker[Session], interval_s: float = SYNC_INTERVAL_S):
        self._settings, self._factory, self._interval = settings, factory, interval_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="tennex-sync-agent", daemon=True)

    def start(self) -> None:
        logger.info("Sync agent watching %s every %.0f s", self._settings.exchange_dir, self._interval)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(timeout=self._interval + 5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                sync_once(self._settings, self._factory)
            except Exception:  # keep the agent alive; the next round tries again
                logger.exception("Sync round failed")
            self._stop.wait(self._interval)


def describe_mode(settings: Settings) -> str:
    """One line for the start-up log: which runner new matches use."""
    if settings.processing_mode == JobRunner.COLAB.value:
        return f"colab (exchange folder {settings.exchange_dir})"
    return f"local ({Path(settings.vision_python)})"
