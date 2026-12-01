"""The processing queue (refinement 1; FR17.1, FR17.16).

The API only writes job rows here; a runner (app/runners/) does the processing:
    local  scripts/worker.py on this PC (PROCESSING_MODE=local, the default)
    colab  Google Colab through the Drive exchange folder (PROCESSING_MODE=colab)

Rules of the queue:
  * One job runs at a time, oldest first (FR17.1, FR6.6), whichever runner it uses.
  * A job's runner is fixed when it starts (jobs.runner). It comes from PROCESSING_MODE, unless
    the job was queued for a specific runner (e.g. "process on this PC instead").
  * When a job ends the next one is started: by the local worker itself, or by the sync agent
    for Colab jobs, so the queue keeps moving without anyone clicking.
"""

from __future__ import annotations

import ctypes
import logging
import os
import sys
from datetime import datetime, timezone

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Job, JobRunner, JobStatus, Match, MatchStatus
from app.runners import get_runner
from app.runners.local import Launcher

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
STALE_WORKER_MESSAGE = "Processing stopped unexpectedly (the worker process is no longer running)"

_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def _now() -> datetime:
    return datetime.now(timezone.utc)


def active_job(db: Session, match_id: int) -> Job | None:
    """The queued or running job of a match, if any (at most one per match)."""
    return db.scalar(
        select(Job).where(Job.match_id == match_id, Job.status.in_(ACTIVE_JOB_STATUSES)).order_by(Job.id)
    )


def latest_job(db: Session, match_id: int) -> Job | None:
    return db.scalar(select(Job).where(Job.match_id == match_id).order_by(Job.id.desc()))


def queue_job(db: Session, match: Match, runner: JobRunner | None = None) -> Job:
    """Add the match to the processing queue (FR6.6: status Queued). The caller commits.

    `runner` forces where it will run; None means "whatever PROCESSING_MODE says when it starts".
    """
    job = Job(match_id=match.id, status=JobStatus.QUEUED.value, progress=0.0,
              runner=runner.value if runner else None)
    match.status = MatchStatus.QUEUED.value
    match.progress = 0.0
    match.error_message = None
    db.add(job)
    return job


def fail_job(db: Session, job: Job, message: str) -> None:
    """FR17.16: stop the match and keep the reason for its owner. The caller commits."""
    job.status, job.error, job.finished_at = JobStatus.FAILED.value, message, _now()
    match = db.get(Match, job.match_id)
    if match is not None:
        match.status, match.error_message = MatchStatus.FAILED.value, message


def pid_alive(pid: int | None) -> bool:
    """Whether a process with this id is running. (os.kill(pid, 0) would terminate it on Windows.)"""
    if not pid or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        code = ctypes.c_ulong()
        return bool(kernel32.GetExitCodeProcess(handle, ctypes.byref(code))) and code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


def fail_stale_jobs(db: Session) -> int:
    """Local jobs whose worker process died (killed, PC restarted) would block the queue forever:
    mark them failed. Colab jobs have no process on this PC and are left alone (a closed Colab
    tab is resumed by running the notebook again). Commits. Returns how many were failed."""
    running_local = select(Job).where(
        Job.status == JobStatus.RUNNING.value,
        or_(Job.runner.is_(None), Job.runner == JobRunner.LOCAL.value),
    )
    stale = [job for job in db.scalars(running_local) if not pid_alive(job.pid)]
    for job in stale:
        logger.warning("Job %s (match %s): worker pid %s is gone; marking failed", job.id, job.match_id, job.pid)
        fail_job(db, job, STALE_WORKER_MESSAGE)
    if stale:
        db.commit()
    return len(stale)


def start_worker_if_idle(settings: Settings, db: Session, launcher: Launcher | None = None) -> Job | None:
    """Start the oldest queued job when no job is running. Commits.

    Returns the job that was started, or None. When the chosen runner is not available (no
    .venv-vision for local, no Drive folder for colab) the job stays queued with a warning in the
    log; it is never silently moved to the other runner.
    """
    fail_stale_jobs(db)
    if db.scalar(select(Job.id).where(Job.status == JobStatus.RUNNING.value)) is not None:
        return None
    job = db.scalar(select(Job).where(Job.status == JobStatus.QUEUED.value).order_by(Job.created_at, Job.id))
    if job is None:
        return None

    runner_name = job.runner or settings.processing_mode
    runner = get_runner(runner_name)
    reason = runner.unavailable_reason(settings)
    if reason is not None:
        logger.warning("Match %s stays queued (%s runner): %s", job.match_id, runner_name, reason)
        return None
    try:
        runner.start(settings, db, job, launcher)
    except OSError as exc:
        fail_job(db, job, f"The worker could not be started: {exc}")
        db.commit()
        logger.exception("Could not start the %s runner for match %s", runner_name, job.match_id)
        return None
    db.commit()
    logger.info("Started match %s (job %s) on the %s runner", job.match_id, job.id, runner_name)
    return job
