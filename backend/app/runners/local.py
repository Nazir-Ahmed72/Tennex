"""Runner "local": process the job on this PC (PROCESSING_MODE=local).

The API starts scripts/worker.py with the vision environment's Python (VISION_PYTHON) as a
separate, detached process. The worker runs the pipeline and writes its progress into the
database itself (app/worker.py). This is the Phase 4 behaviour, moved here unchanged from
app/jobs.py so that each runner lives in its own file.
"""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Callable
from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import REPO_ROOT, Settings
from app.db.models import Job, JobRunner, JobStatus, Match, MatchStatus

NAME = JobRunner.LOCAL.value
WORKER_SCRIPT = REPO_ROOT / "scripts" / "worker.py"

# Windows process flags: own process group (Ctrl+C in the API console does not stop the worker)
# and no console window.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

# (settings, match_id) -> pid of the started worker. Tests pass a fake one.
Launcher = Callable[[Settings, int], int]


def unavailable_reason(settings: Settings) -> str | None:
    """Why this runner cannot start a job right now, or None when it can."""
    if not settings.vision_python.is_file():
        return f"VISION_PYTHON {settings.vision_python} not found (is .venv-vision installed?)"
    return None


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


def start(settings: Settings, db: Session, job: Job, launcher: Launcher | None = None) -> None:
    """Start the worker process and mark the job running. Raises OSError if it cannot start.
    The caller commits.

    The job is marked running here, not only by the worker, so a second launch right after
    already sees that a job is running.
    """
    pid = (launcher or popen_worker)(settings, job.match_id)
    job.status, job.runner, job.pid = JobStatus.RUNNING.value, NAME, pid
    job.started_at = datetime.now(timezone.utc)
    match = db.get(Match, job.match_id)
    if match is not None:
        match.status = MatchStatus.PROCESSING.value
