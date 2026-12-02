"""Runs the vision stack (Modules 1-4) for one match: frames -> ball -> court -> players.

Each stage is resumable (see stages.py); running again skips finished stages
and continues an interrupted one. Heavy imports (torch, ultralytics, catboost)
happen only when their stage actually runs.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from pathlib import Path

import numpy as np

from app.config import Settings
from app.contracts.manifest import StageName
from app.contracts.tracks import read_track
from app.pipeline.device import get_device
from app.pipeline.ingestion import ingest_video
from app.pipeline.stages import DEFAULT_CHUNK_SIZE, OnProgress, load_match_manifest, run_chunked_stage
from app.pipeline.video import FrameReader
from app.storage import track_path

logger = logging.getLogger(__name__)

VISION_STAGES = (StageName.BALL, StageName.COURT, StageName.PLAYERS)


def _segment_ids(settings: Settings, match_id: int) -> np.ndarray:
    frames = read_track(track_path(settings.data_dir, match_id, "frames"), "frames")
    return frames["segment_id"].to_numpy()


def run_ball(settings: Settings, match_id: int, device: str, chunk_size: int, force: bool,
             on_progress: OnProgress | None) -> Path:
    from app.pipeline.ball import BALL_MODEL, BOUNCE_WEIGHTS, BallTracker, BounceModel, finalize_ball_track

    manifest = load_match_manifest(settings, match_id)
    video = settings.data_dir / manifest.video.path
    segments = _segment_ids(settings, match_id)
    tracker: BallTracker | None = None

    def process(start: int, end: int, previous):
        nonlocal tracker
        tracker = tracker or BallTracker(settings.models_dir / BALL_MODEL.weights, device)
        return tracker.detect_chunk(video, manifest.video.fps, segments, start, end, previous, reader)

    def finalize(df):
        bounce = BounceModel(settings.models_dir / BOUNCE_WEIGHTS)
        # [CHANGE jump-filter 2026-10-17] previous line, kept for reference:
        # return finalize_ball_track(df, segments, bounce)
        return finalize_ball_track(df, segments, bounce, manifest.video.height)

    with FrameReader(video) as reader:  # one open video for all chunks (speed fix 1)
        return run_chunked_stage(settings, match_id, StageName.BALL, process, model=BALL_MODEL, device=device,
                                 chunk_size=chunk_size, finalize=finalize, force=force, on_progress=on_progress)


def run_court(settings: Settings, match_id: int, device: str, chunk_size: int, force: bool,
              on_progress: OnProgress | None) -> Path:
    from app.pipeline.court import COURT_MODEL, COURT_STRIDE, CourtDetector, hold_court

    manifest = load_match_manifest(settings, match_id)
    video = settings.data_dir / manifest.video.path
    segments = _segment_ids(settings, match_id)
    detector: CourtDetector | None = None

    def process(start: int, end: int, previous):
        nonlocal detector
        detector = detector or CourtDetector(settings.models_dir / COURT_MODEL.weights, device)
        return detector.detect_chunk(video, manifest.video.fps, start, end, reader, segments, COURT_STRIDE)

    with FrameReader(video) as reader:  # one open video for all chunks (speed fix 1)
        return run_chunked_stage(settings, match_id, StageName.COURT, process, model=COURT_MODEL, device=device,
                                 chunk_size=chunk_size, force=force, on_progress=on_progress,
                                 finalize=lambda df: hold_court(df, segments, manifest.video.fps))  # FR17.10


def run_players(settings: Settings, match_id: int, device: str, chunk_size: int, force: bool,
                on_progress: OnProgress | None) -> Path:
    from app.pipeline.players import YOLO_WEIGHTS, PlayerDetector, player_model_info

    manifest = load_match_manifest(settings, match_id)
    video = settings.data_dir / manifest.video.path
    segments = _segment_ids(settings, match_id)
    court_file = track_path(settings.data_dir, match_id, "court")
    if not court_file.exists():
        raise FileNotFoundError("players needs court.parquet; run the court stage first")
    court = read_track(court_file, "court")
    detector: PlayerDetector | None = None

    def process(start: int, end: int, previous):
        nonlocal detector
        detector = detector or PlayerDetector(settings.models_dir / YOLO_WEIGHTS, device)
        return detector.detect_chunk(video, manifest.video.fps, segments, court, start, end, previous, reader)

    with FrameReader(video) as reader:  # one open video for all chunks (speed fix 1)
        return run_chunked_stage(settings, match_id, StageName.PLAYERS, process, model=player_model_info(),
                                 device=device, chunk_size=chunk_size, force=force, on_progress=on_progress)


_RUNNERS = {StageName.BALL: run_ball, StageName.COURT: run_court, StageName.PLAYERS: run_players}


def run_vision(
    settings: Settings,
    match_id: int,
    video: Path | None = None,
    stages: Iterable[StageName] = VISION_STAGES,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    force: bool = False,
    on_progress: OnProgress | None = None,
    bounce_rules: bool = True,  # [CHANGE bounce-rules 2026-10-16] new parameter; False = previous behaviour
) -> None:
    """Ingest `video` (if given) and run the requested stages in pipeline order."""
    if video is not None:
        ingest_video(settings, match_id, video, force=force)
    device = get_device(settings.device)
    logger.info("match %s: running on %s", match_id, device)
    wanted = set(stages)
    for stage in VISION_STAGES:  # fixed order: players depends on court
        if stage in wanted:
            _RUNNERS[stage](settings, match_id, device, chunk_size, force, on_progress)

    # Phase 5: play / non-play from court and players (play.py), before the events read it.
    if all(track_path(settings.data_dir, match_id, t).exists() for t in ("court", "players")):
        from app.pipeline.play import mark_play

        mark_play(settings, match_id)

    # [CHANGE bounce-rules 2026-10-16] START - added step; delete this block to go back to the previous version.
    # Cleans the model's bounces with racket-hit rules (see bounce_rules.py). The model's own ball track
    # is kept as ball_model.parquet; scripts/refine_bounces.py --undo restores it.
    if bounce_rules and all(track_path(settings.data_dir, match_id, t).exists() for t in ("ball", "court", "players")):
        from app.pipeline.bounce_rules import refine_match

        refine_match(settings, match_id)
    # [CHANGE bounce-rules 2026-10-16] END
