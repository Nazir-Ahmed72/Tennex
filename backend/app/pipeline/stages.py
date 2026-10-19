"""Chunked, resumable execution of a heavy stage (ball, court, players).

A stage processes the video in chunks of `chunk_size` frames. Each finished
chunk is written to data/tracks/<match_id>/chunks/<stage>/<index>.parquet and
marked complete in the manifest, so a stopped run (Colab disconnect, Ctrl+C)
continues at the first unfinished chunk. When all chunks are done they are
merged, post-processed by `finalize`, and written to <stage>.parquet.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pandas as pd

from app.config import Settings
from app.contracts.common import utcnow
from app.contracts.manifest import (
    ModelInfo,
    RunManifest,
    StageManifest,
    StageName,
    StageStatus,
    chunk_count,
    chunk_frame_range,
    load_manifest,
    save_manifest,
)
from app.contracts.tracks import empty_track, read_track, write_track
from app.storage import chunk_path, manifest_path, track_path

logger = logging.getLogger(__name__)

DEFAULT_CHUNK_SIZE = 1000

# (start, end, previous chunk or None) -> rows for frames [start, end)
ProcessChunk = Callable[[int, int, "pd.DataFrame | None"], pd.DataFrame]
Finalize = Callable[[pd.DataFrame], pd.DataFrame]
OnProgress = Callable[[StageName, float], None]


def load_match_manifest(settings: Settings, match_id: int) -> RunManifest:
    path = manifest_path(settings.data_dir, match_id)
    if not path.exists():
        raise FileNotFoundError(f"No manifest for match {match_id} ({path}); run ingestion first")
    return load_manifest(path)


def stage_is_done(settings: Settings, match_id: int, stage: StageName) -> bool:
    manifest = load_match_manifest(settings, match_id)
    st = manifest.stages.get(stage)
    return (
        st is not None
        and st.status == StageStatus.DONE
        and track_path(settings.data_dir, match_id, stage.value).exists()
    )


def _prepare_stage(
    manifest: RunManifest, stage: StageName, model: ModelInfo | None, device: str | None, chunk_size: int
) -> StageManifest:
    """Reuse finished chunks only if they were made with the same model and chunk size."""
    total = chunk_count(manifest.video.frame_count, chunk_size)
    old = manifest.stages.get(stage)
    if old is not None and old.chunk_size == chunk_size and old.model == model and old.total_chunks == total:
        st = old
    else:
        st = StageManifest(chunk_size=chunk_size, total_chunks=total, model=model)
    st.device = device  # type: ignore[assignment]
    st.status = StageStatus.RUNNING
    st.error = None
    st.finished_at = None
    st.started_at = st.started_at or utcnow()
    manifest.stages[stage] = st
    return st


def run_chunked_stage(
    settings: Settings,
    match_id: int,
    stage: StageName,
    process_chunk: ProcessChunk,
    *,
    model: ModelInfo | None = None,
    device: str | None = None,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    finalize: Finalize | None = None,
    force: bool = False,
    on_progress: OnProgress | None = None,
) -> Path:
    """Run (or resume) one stage and return the path of its merged track file."""
    data_dir = settings.data_dir
    track = stage.value
    out_path = track_path(data_dir, match_id, track, create_dir=True)
    m_path = manifest_path(data_dir, match_id)

    if not force and stage_is_done(settings, match_id, stage):
        logger.info("match %s: %s already done, skipping", match_id, track)
        return out_path

    manifest = load_match_manifest(settings, match_id)
    if force:
        manifest.stages.pop(stage, None)
    st = _prepare_stage(manifest, stage, model, device, chunk_size)
    # A chunk marked done whose file has gone missing is redone.
    st.completed_chunks = [
        i for i in st.completed_chunks if chunk_path(data_dir, match_id, track, i).exists()
    ]
    save_manifest(manifest, m_path)

    try:
        while (index := st.next_chunk()) is not None:
            start, end = chunk_frame_range(index, chunk_size, manifest.video.frame_count)
            previous = None
            if index > 0 and (index - 1) in st.completed_chunks:
                previous = read_track(chunk_path(data_dir, match_id, track, index - 1), track)
            logger.info("match %s: %s chunk %d/%d (frames %d-%d)", match_id, track, index + 1,
                        st.total_chunks, start, end - 1)
            rows = process_chunk(start, end, previous)
            write_track(rows, chunk_path(data_dir, match_id, track, index, create_dir=True), track)
            st.mark_chunk_done(index)
            save_manifest(manifest, m_path)
            if on_progress:
                on_progress(stage, st.progress)

        parts = [read_track(chunk_path(data_dir, match_id, track, i), track) for i in range(st.total_chunks)]
        merged = pd.concat(parts, ignore_index=True) if parts else empty_track(track)
        if finalize is not None:
            merged = finalize(merged)
        write_track(merged, out_path, track)
    except BaseException as exc:  # also KeyboardInterrupt: record it, the chunks done so far are kept
        st.status = StageStatus.FAILED
        st.error = f"{type(exc).__name__}: {exc}"
        save_manifest(manifest, m_path)
        raise

    st.status = StageStatus.DONE
    st.output = out_path.name
    st.finished_at = utcnow()
    save_manifest(manifest, m_path)
    logger.info("match %s: %s done -> %s", match_id, track, out_path)
    return out_path
