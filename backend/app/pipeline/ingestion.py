"""Module 1: video ingestion.

Copies the video into data/raw/<match_id>/, reads its metadata, finds camera
cuts and writes frames.parquet plus a fresh manifest. Every later stage reads
the frame count, fps and cut segments from here.
"""

from __future__ import annotations

import logging
import shutil
from collections.abc import Sequence
from pathlib import Path

import numpy as np
import pandas as pd

from app.config import Settings
from app.contracts.common import utcnow
from app.contracts.manifest import (
    ModelInfo,
    RunManifest,
    StageManifest,
    StageName,
    StageStatus,
    load_manifest,
    save_manifest,
)
from app.contracts.tracks import write_track
from app.pipeline.video import frame_times_ms, probe_video
from app.storage import manifest_path, match_dir, track_path

logger = logging.getLogger(__name__)

CUT_DETECTOR = ModelInfo(name="PySceneDetect ContentDetector", weights="none", version="0.6.1")


def detect_cuts(video_path: Path) -> list[int]:
    """Frame indices where a new camera shot starts (frame 0 is never included)."""
    from scenedetect import ContentDetector, detect

    scenes = detect(str(video_path), ContentDetector(), show_progress=False)
    return [start.get_frames() for start, _ in scenes[1:]]


def build_frames_track(frame_count: int, fps: float, cuts: Sequence[int]) -> pd.DataFrame:
    frame_idx = np.arange(frame_count, dtype=np.int32)
    is_cut = np.zeros(frame_count, dtype=bool)
    valid_cuts = [c for c in cuts if 0 < c < frame_count]
    is_cut[valid_cuts] = True
    return pd.DataFrame(
        {
            "frame_idx": frame_idx,
            "t_ms": frame_times_ms(frame_idx, fps),
            "segment_id": np.cumsum(is_cut).astype(np.int32),
            "is_cut": is_cut,
            # Not classified yet: everything counts as play until the PLAY step (play.py) runs.
            "is_play": np.ones(frame_count, dtype=bool),
        }
    )


def _copy_into_raw(settings: Settings, match_id: int, source: Path) -> Path:
    dest = match_dir(settings.data_dir, "raw", match_id, create=True) / source.name
    if dest.resolve() != source.resolve() and (not dest.exists() or dest.stat().st_size != source.stat().st_size):
        logger.info("copying %s -> %s", source, dest)
        shutil.copy2(source, dest)
    return dest


def ingest_video(settings: Settings, match_id: int, source: Path, force: bool = False) -> RunManifest:
    """Register a video for a match and write frames.parquet. Safe to call again (skips finished work)."""
    if not source.exists():
        raise FileNotFoundError(f"Video not found: {source}")
    video_path = _copy_into_raw(settings, match_id, source)
    rel_path = video_path.relative_to(settings.data_dir).as_posix()

    m_path = manifest_path(settings.data_dir, match_id, create_dir=True)
    frames_path = track_path(settings.data_dir, match_id, "frames")
    if not force and m_path.exists() and frames_path.exists():
        manifest = load_manifest(m_path)
        frames_stage = manifest.stages.get(StageName.FRAMES)
        if manifest.video.path == rel_path and frames_stage and frames_stage.status == StageStatus.DONE:
            logger.info("match %s: ingestion already done", match_id)
            return manifest

    info = probe_video(video_path, rel_path)
    logger.info("match %s: %d frames, %.2f fps, %dx%d", match_id, info.frame_count, info.fps, info.width,
                info.height)

    # A new or replaced video invalidates everything computed from the old one.
    manifest = RunManifest(match_id=match_id, video=info)
    stage = StageManifest(model=CUT_DETECTOR, total_chunks=1, chunk_size=max(info.frame_count, 1),
                          status=StageStatus.RUNNING, started_at=utcnow())
    manifest.stages[StageName.FRAMES] = stage
    save_manifest(manifest, m_path)

    cuts = detect_cuts(video_path)
    logger.info("match %s: %d camera cuts", match_id, len(cuts))
    write_track(build_frames_track(info.frame_count, info.fps, cuts), frames_path, "frames")

    stage.mark_chunk_done(0)
    stage.status = StageStatus.DONE
    stage.output = frames_path.name
    stage.finished_at = utcnow()
    save_manifest(manifest, m_path)
    return manifest
