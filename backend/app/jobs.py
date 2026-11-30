"""Processing jobs as seen by the API (refinement 1).

The API only writes rows here; the worker process (scripts/worker.py, .venv-vision) runs them.
Matches are processed one at a time in first-in, first-out order (FR17.1, FR6.6).
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Job, JobStatus, Match, MatchStatus

logger = logging.getLogger(__name__)

ACTIVE_JOB_STATUSES = (JobStatus.QUEUED.value, JobStatus.RUNNING.value)


def active_job(db: Session, match_id: int) -> Job | None:
    """The queued or running job of a match, if any (at most one per match)."""
    return db.scalar(
        select(Job).where(Job.match_id == match_id, Job.status.in_(ACTIVE_JOB_STATUSES)).order_by(Job.id)
    )


def queue_job(db: Session, match: Match) -> Job:
    """Add the match to the processing queue (FR6.6: status Queued). The caller commits."""
    job = Job(match_id=match.id, status=JobStatus.QUEUED.value, progress=0.0)
    match.status = MatchStatus.QUEUED.value
    match.progress = 0.0
    match.error_message = None
    db.add(job)
    return job


def start_worker_if_idle(settings: Settings, db: Session) -> None:
    """Start the worker for the oldest queued job when nothing is running.

    Phase 4 fills this in (subprocess with VISION_PYTHON, pid stored on the job). Until then
    queued jobs wait, and the pipeline can still be run from the command line.
    """
    logger.info("Worker launch not available yet; queued jobs wait (data dir %s)", settings.data_dir)
