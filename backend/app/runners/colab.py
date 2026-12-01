"""Runner "colab": process the job on Google Colab (PROCESSING_MODE=colab).

Starting a Colab job only marks it as running with the stage "colab_sending". Everything that
touches the Drive exchange folder happens in the background, in app/sync_agent.py, so an upload
request never waits while a large video is copied. A Colab job then goes through these stages,
shown on the status page:

    colab_sending    the PC is copying the video into the exchange folder
    colab_waiting    the video is there; waiting for the Colab notebook to pick the job up
    frames ... events  Colab is running the pipeline (from progress.json)
    colab_receiving  Colab has finished; waiting for the result files to sync to this PC
    (then the results are imported and the match is completed)

There is no process on this PC to watch, so a Colab job has no pid and is never treated as a
dead local worker.
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.config import Settings
from app.db.models import Job, JobRunner, JobStatus, Match, MatchStatus

NAME = JobRunner.COLAB.value

STAGE_SENDING = "colab_sending"
STAGE_WAITING = "colab_waiting"
STAGE_RECEIVING = "colab_receiving"

# What the status page says for each Colab-only stage.
STAGE_TEXT = {
    STAGE_SENDING: "Sending the video to Google Drive for Colab",
    STAGE_WAITING: "Waiting for Colab: open the Tennex Colab notebook and run it",
    STAGE_RECEIVING: "Colab finished; receiving the results from Google Drive",
}


def unavailable_reason(settings: Settings) -> str | None:
    """Why this runner cannot start a job right now, or None when it can."""
    if settings.exchange_dir is None:
        return "EXCHANGE_DIR is not set in .env"
    if not settings.exchange_dir.is_dir():
        return f"Drive exchange folder {settings.exchange_dir} not found (is Google Drive for desktop running?)"
    return None


def start(settings: Settings, db: Session, job: Job, launcher: object = None) -> None:
    """Mark the job as handed to Colab; the sync agent copies the video on its next round.
    The caller commits. (`launcher` is accepted for the same call shape as the local runner.)"""
    job.status, job.runner, job.pid = JobStatus.RUNNING.value, NAME, None
    job.stage, job.progress = STAGE_SENDING, 0.0
    job.started_at = datetime.now(timezone.utc)
    match = db.get(Match, job.match_id)
    if match is not None:
        match.status = MatchStatus.PROCESSING.value
