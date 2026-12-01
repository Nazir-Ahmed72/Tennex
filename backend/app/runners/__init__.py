"""Where a job is processed: one module per place (Phase 4b, docs/processing.md).

    local.py   this PC: start scripts/worker.py in .venv-vision (the Phase 4 behaviour)
    colab.py   Google Colab: hand the job over through the Drive exchange folder

app/jobs.py decides WHICH job runs next (one at a time, oldest first) and asks the runner chosen
for that job to start it. The runners never decide the order, and the queue never knows how a
runner works. PROCESSING_MODE in .env picks the runner for new jobs; a job keeps the runner it
started with (jobs.runner), so switching the mode never disturbs a job that is under way.
"""

from __future__ import annotations

from app.db.models import JobRunner
from app.runners import colab, local

RUNNERS = {JobRunner.LOCAL.value: local, JobRunner.COLAB.value: colab}


def get_runner(name: str):  # noqa: ANN201 (returns one of the runner modules)
    """The runner module for a JobRunner value."""
    try:
        return RUNNERS[name]
    except KeyError:
        raise ValueError(f"Unknown runner {name!r}; expected one of {sorted(RUNNERS)}") from None
