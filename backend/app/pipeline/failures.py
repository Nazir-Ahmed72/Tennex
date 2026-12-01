"""How a processing failure is described to the match owner (FR17.16).

Shared by the local worker (app/worker.py) and the Colab worker (app/colab_worker.py), so a
failure reads the same wherever the match was processed. Imports nothing heavy.
"""

from __future__ import annotations

from app.contracts.manifest import StageName


def describe_failure(exc: BaseException, stage: StageName | str | None) -> str:
    """'Processing stopped at the <stage> stage: <reason>'."""
    name = stage.value if isinstance(stage, StageName) else stage
    where = f" at the {name} stage" if name else ""
    cause = getattr(exc, "cause", None) or exc  # StageFailed carries the original error
    reason = str(cause) or type(cause).__name__
    return f"Processing stopped{where}: {reason}"
