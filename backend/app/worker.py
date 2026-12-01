"""Process one queued match and report through the database (refinement 1; FR17.1, FR17.16).

Runs in the vision environment (scripts/worker.py). The API never imports this module: it
imports the orchestrator, and with it the model stack.

Steps: take the match's job and mark it running -> run_match with a progress callback that
writes stage and progress to the jobs and matches rows -> load events and game states into
their tables (the JSONL files stay on disk) -> mark completed, or failed with the stage and
reason -> start the next queued job.
"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy.orm import Session, sessionmaker

from app.config import Settings
from app.contracts.manifest import StageName
from app.db.models import Job, JobStatus, Match, MatchStatus
from app.jobs import active_job, fail_job, start_worker_if_idle
from app.results import apply_video_info, load_results

logger = logging.getLogger(__name__)

# Progress writes are throttled so a fast stage does not hammer the database; a new stage and
# the end of a stage are always written.
PROGRESS_WRITE_INTERVAL_S = 1.0

Runner = Callable[..., object]  # signature of app.pipeline.orchestrator.run_match


def _now() -> datetime:
    return datetime.now(timezone.utc)


class ProgressWriter:
    """on_progress callback for run_match: writes the current stage and overall progress."""

    def __init__(self, factory: sessionmaker[Session], job_id: int, match_id: int):
        self._factory, self._job_id, self._match_id = factory, job_id, match_id
        self._last_stage: StageName | None = None
        self._last_write = 0.0
        self.stage: StageName | None = None

    def __call__(self, stage: StageName, progress: float) -> None:
        self.stage = stage
        now = time.monotonic()
        if stage == self._last_stage and now - self._last_write < PROGRESS_WRITE_INTERVAL_S:
            return
        self._last_stage, self._last_write = stage, now
        with self._factory() as db:
            job, match = db.get(Job, self._job_id), db.get(Match, self._match_id)
            job.stage, job.progress = stage.value, round(progress, 4)
            match.progress = job.progress
            db.commit()


def claim_job(db: Session, match: Match) -> Job:
    """The match's queued or running job, marked running by this process. A job is created when
    the worker is started by hand for a match that was never queued. Commits."""
    job = active_job(db, match.id)
    if job is None:
        job = Job(match_id=match.id)
        db.add(job)
    job.status, job.pid, job.error = JobStatus.RUNNING.value, os.getpid(), None
    job.started_at = job.started_at or _now()
    match.status, match.error_message = MatchStatus.PROCESSING.value, None
    db.commit()
    return job


def _finish(factory: sessionmaker[Session], settings: Settings, job_id: int, match_id: int) -> None:
    """Load the results and mark the job done, in one transaction."""
    from app.pipeline.stages import load_match_manifest

    with factory() as db:
        match, job = db.get(Match, match_id), db.get(Job, job_id)
        events, states = load_results(db, settings.data_dir, match_id)
        apply_video_info(match, load_match_manifest(settings, match_id))
        job.status, job.progress, job.finished_at, job.error = JobStatus.DONE.value, 1.0, _now(), None
        match.status, match.progress, match.error_message = MatchStatus.COMPLETED.value, 1.0, None
        db.commit()
    logger.info("Match %s completed: %d events, %d score states", match_id, events, states)


def _fail(factory: sessionmaker[Session], job_id: int, message: str) -> None:
    with factory() as db:
        fail_job(db, db.get(Job, job_id), message)
        db.commit()


def failure_message(exc: BaseException, stage: StageName | None) -> str:
    """FR17.16: the owner sees the stage and the reason."""
    where = f" at the {stage.value} stage" if stage else ""
    cause = getattr(exc, "cause", None) or exc  # StageFailed carries the original error
    reason = str(cause) or type(cause).__name__
    return f"Processing stopped{where}: {reason}"


def process_match(settings: Settings, factory: sessionmaker[Session], match_id: int,
                  runner: Runner | None = None, start_next: bool = True) -> bool:
    """Process one match. Returns True when it completed. Never raises for a pipeline failure:
    the failure is recorded on the job and the match instead."""
    if runner is None:
        from app.pipeline.orchestrator import run_match as runner
    with factory() as db:
        match = db.get(Match, match_id)
        if match is None:
            raise LookupError(f"Match {match_id} does not exist")
        job = claim_job(db, match)
        job_id, best_of = job.id, match.best_of
        video = settings.data_dir / match.video_path if match.video_path else None

    progress = ProgressWriter(factory, job_id, match_id)
    logger.info("Processing match %s (job %s, pid %s)", match_id, job_id, os.getpid())
    try:
        runner(settings, match_id, progress, video=video, best_of=best_of)
        _finish(factory, settings, job_id, match_id)
        ok = True
    except Exception as exc:  # recorded for the owner (FR17.16); Ctrl+C still stops the worker
        stage = getattr(exc, "stage", None) or progress.stage
        message = failure_message(exc, stage)
        logger.exception("Match %s failed: %s", match_id, message)
        _fail(factory, job_id, message)
        ok = False
    if start_next:
        with factory() as db:
            start_worker_if_idle(settings, db)
    return ok
