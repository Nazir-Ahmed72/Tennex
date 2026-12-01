"""Processing jobs and the worker launcher (refinement 1; FR17.1, FR17.16).

The API only writes job rows and starts the worker process; the worker (scripts/worker.py,
running in .venv-vision) does the processing and reports progress back through the jobs table.
One job runs at a time, oldest first (FR17.1, FR6.6). When a worker finishes it starts the next
queued job itself, so the queue keeps moving without the API.
"""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import REPO_ROOT, Settings
from app.db.models import Job, JobStatus, Match, MatchStatus

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)
WORKER_SCRIPT = REPO_ROOT / "scripts" / "worker.py"
STALE_WORKER_MESSAGE = "Processing stopped unexpectedly (the worker process is no longer running)"

# Windows process flags: own process group (Ctrl+C in the API console does not stop the worker)
# and no console window.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259

# (settings, match_id) -> pid of the started worker
Launcher = Callable[[Settings, int], int]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def active_job(db: Session, match_id: int) -> Job | None:
    """The queued or running job of a match, if any (at most one per match)."""
    return db.scalar(
        select(Job).where(Job.match_id == match_id, Job.status.in_(ACTIVE_JOB_STATUSES)).order_by(Job.id)
    )


def latest_job(db: Session, match_id: int) -> Job | None:
    return db.scalar(select(Job).where(Job.match_id == match_id).order_by(Job.id.desc()))


def queue_job(db: Session, match: Match) -> Job:
    """Add the match to the processing queue (FR6.6: status Queued). The caller commits."""
    job = Job(match_id=match.id, status=JobStatus.QUEUED.value, progress=0.0)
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
    """Running jobs whose worker died (killed, PC restarted) would block the queue forever.
    Mark them failed. Commits. Returns how many were failed."""
    stale = [job for job in db.scalars(select(Job).where(Job.status == JobStatus.RUNNING.value))
             if not pid_alive(job.pid)]
    for job in stale:
        logger.warning("Job %s (match %s): worker pid %s is gone; marking failed", job.id, job.match_id, job.pid)
        fail_job(db, job, STALE_WORKER_MESSAGE)
    if stale:
        db.commit()
    return len(stale)


def popen_worker(settings: Settings, match_id: int) -> int:
    """Start scripts/worker.py in the vision environment, detached from the API process.
    Its output goes to logs/worker_<match_id>.log."""
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    log_file = (settings.log_dir / f"worker_{match_id}.log").open("ab")
    flags = (_CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW) if sys.platform == "win32" else 0
    try:
        process = subprocess.Popen(  # noqa: S603 (fixed executable and arguments, no shell)
            [str(settings.vision_python), str(WORKER_SCRIPT), "--match-id", str(match_id)],
            cwd=str(REPO_ROOT), stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=flags, start_new_session=sys.platform != "win32",
        )
    finally:
        log_file.close()  # the child has its own handle
    return process.pid


def start_worker_if_idle(settings: Settings, db: Session, launcher: Launcher = popen_worker) -> Job | None:
    """Start the worker for the oldest queued job when no job is running. Commits.

    Returns the job that was started, or None. Without a vision environment (VISION_PYTHON
    missing) jobs stay queued and a warning is logged; they can still be processed elsewhere
    and imported (scripts/import_tracks.py).
    """
    fail_stale_jobs(db)
    if db.scalar(select(Job.id).where(Job.status == JobStatus.RUNNING.value)) is not None:
        return None
    job = db.scalar(select(Job).where(Job.status == JobStatus.QUEUED.value).order_by(Job.created_at, Job.id))
    if job is None:
        return None
    if not settings.vision_python.is_file():
        logger.warning("VISION_PYTHON %s not found; match %s stays queued", settings.vision_python, job.match_id)
        return None
    try:
        pid = launcher(settings, job.match_id)
    except OSError as exc:
        fail_job(db, job, f"The worker could not be started: {exc}")
        db.commit()
        logger.exception("Could not start the worker for match %s", job.match_id)
        return None
    # Marked running here, not only by the worker, so a second launch right after sees it.
    job.status, job.pid, job.started_at = JobStatus.RUNNING.value, pid, _now()
    match = db.get(Match, job.match_id)
    if match is not None:
        match.status = MatchStatus.PROCESSING.value
    db.commit()
    logger.info("Started worker pid %s for match %s (job %s)", pid, job.match_id, job.id)
    return job
