"""One entry point that processes a match end to end (refinement 2).

    run_match(settings, match_id, on_progress)

runs ingestion -> ball -> court -> players -> play -> bounce rules -> events in that order. Every stage
is recorded in the manifest, so running again skips what is finished and continues an
interrupted stage. The worker (scripts/worker.py) and the CLI use this; the web API never
imports it (it pulls in the model stack, which lives only in .venv-vision).

Heavy model libraries are imported only when their stage actually runs (see vision.py).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from app.config import Settings
from app.contracts.manifest import RunManifest, StageName
from app.pipeline.stages import DEFAULT_CHUNK_SIZE, load_match_manifest, stage_is_done, stage_is_fresh
from app.storage import manifest_path

logger = logging.getLogger(__name__)

# Fixed order: players needs court; play needs court and players; bounce rules need ball, court
# and players; events need all.
STAGE_ORDER = (
    StageName.FRAMES,
    StageName.BALL,
    StageName.COURT,
    StageName.PLAYERS,
    StageName.PLAY,
    StageName.BOUNCE_RULES,
    StageName.EVENTS,
)
# Share of the total processing time per stage, measured roughly on CPU runs (ball tracking
# dominates). Only used to turn per-stage progress into one progress bar.
STAGE_WEIGHTS = {
    StageName.FRAMES: 0.05,
    StageName.BALL: 0.45,
    StageName.COURT: 0.20,
    StageName.PLAYERS: 0.23,
    StageName.PLAY: 0.01,
    StageName.BOUNCE_RULES: 0.02,
    StageName.EVENTS: 0.04,
}
# The single-step stages re-run when a stage they read finished after them.
UPSTREAM = {
    StageName.PLAY: (StageName.COURT, StageName.PLAYERS),
    StageName.BOUNCE_RULES: (StageName.BALL, StageName.COURT, StageName.PLAYERS),
    StageName.EVENTS: (StageName.BALL, StageName.COURT, StageName.PLAYERS, StageName.PLAY, StageName.BOUNCE_RULES),
}

# (stage now running, overall progress 0..1)
ProgressCallback = Callable[[StageName, float], None]


class StageFailed(RuntimeError):
    """A stage raised; carries the stage so the job can report where processing stopped (FR17.16)."""

    def __init__(self, stage: StageName, cause: BaseException):
        super().__init__(f"{stage.value}: {type(cause).__name__}: {cause}")
        self.stage, self.cause = stage, cause


def overall_progress(stage: StageName, stage_progress: float) -> float:
    """Weighted progress across all stages, given progress within the current one."""
    done = sum(STAGE_WEIGHTS[s] for s in STAGE_ORDER[: STAGE_ORDER.index(stage)])
    return min(1.0, done + STAGE_WEIGHTS[stage] * max(0.0, min(1.0, stage_progress)))


def _frames_done(settings: Settings, match_id: int) -> bool:
    return manifest_path(settings.data_dir, match_id).exists() and stage_is_done(settings, match_id, StageName.FRAMES)


def _run_frames(settings: Settings, match_id: int, video: Path | None, force: bool) -> None:
    from app.pipeline.ingestion import ingest_video

    if video is None:
        raise FileNotFoundError(f"match {match_id} has not been ingested and no video was given")
    ingest_video(settings, match_id, video, force=force)


def _run_play(settings: Settings, match_id: int) -> None:
    from app.pipeline.play import mark_play

    mark_play(settings, match_id)


def _run_bounce_rules(settings: Settings, match_id: int) -> None:
    from app.pipeline.bounce_rules import refine_match

    refine_match(settings, match_id)


def _run_events(settings: Settings, match_id: int, best_of: int) -> None:
    from app.pipeline.event_engine import run_events
    from app.pipeline.scoring import MatchRules, ScoreKeeper

    run_events(settings, match_id, ScoreKeeper(match_id, rules=MatchRules(best_of=best_of)))


def _should_skip(settings: Settings, match_id: int, stage: StageName, force: bool) -> bool:
    if force:
        return False
    if stage == StageName.FRAMES:
        return _frames_done(settings, match_id)
    if stage in UPSTREAM:
        return stage_is_fresh(settings, match_id, stage, UPSTREAM[stage])
    return stage_is_done(settings, match_id, stage)


def run_match(
    settings: Settings,
    match_id: int,
    on_progress: ProgressCallback | None = None,
    *,
    video: Path | None = None,
    best_of: int = 3,
    force: bool = False,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
) -> RunManifest:
    """Process a match. `video` is needed only if the match has not been ingested yet."""
    from app.pipeline.device import get_device
    from app.pipeline.vision import run_ball, run_court, run_players

    report = on_progress or (lambda _stage, _p: None)
    device: str | None = None
    for stage in STAGE_ORDER:
        if _should_skip(settings, match_id, stage, force):
            logger.info("match %s: %s already done, skipping", match_id, stage.value)
            report(stage, overall_progress(stage, 1.0))
            continue
        report(stage, overall_progress(stage, 0.0))
        logger.info("match %s: running %s", match_id, stage.value)
        try:
            if stage == StageName.FRAMES:
                _run_frames(settings, match_id, video, force)
            elif stage in (StageName.BALL, StageName.COURT, StageName.PLAYERS):
                device = device or get_device(settings.device)
                runner = {StageName.BALL: run_ball, StageName.COURT: run_court, StageName.PLAYERS: run_players}[stage]
                runner(settings, match_id, device, chunk_size, force,
                       lambda s, p: report(s, overall_progress(s, p)))
            elif stage == StageName.PLAY:
                _run_play(settings, match_id)
            elif stage == StageName.BOUNCE_RULES:
                _run_bounce_rules(settings, match_id)
            else:
                _run_events(settings, match_id, best_of)
        except Exception as exc:  # KeyboardInterrupt is not a stage failure: let it through
            raise StageFailed(stage, exc) from exc
        report(stage, overall_progress(stage, 1.0))
    return load_match_manifest(settings, match_id)
