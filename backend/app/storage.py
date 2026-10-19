"""Standard file locations for each match.

Every module uses these helpers instead of building paths by hand, so the
layout below is the only place the folder structure is defined:

    data/raw/<match_id>/            original video
    data/tracks/<match_id>/         Parquet tracks + manifest.json (see contracts/)
    data/media/<match_id>/          generated audio, highlights, reports
"""

from __future__ import annotations

import shutil
from pathlib import Path

from app.contracts.tracks import TRACK_SCHEMAS

AREAS = ("raw", "tracks", "media")
MANIFEST_NAME = "manifest.json"


def match_dir(data_dir: Path, area: str, match_id: int, create: bool = False) -> Path:
    if area not in AREAS:
        raise ValueError(f"Unknown storage area {area!r}; expected one of {AREAS}")
    if match_id <= 0:
        raise ValueError(f"match_id must be positive, got {match_id}")
    path = data_dir / area / str(match_id)
    if create:
        path.mkdir(parents=True, exist_ok=True)
    return path


def track_path(data_dir: Path, match_id: int, track: str, create_dir: bool = False) -> Path:
    """Path of a per-frame track file, e.g. data/tracks/7/ball.parquet."""
    if track not in TRACK_SCHEMAS:
        raise ValueError(f"Unknown track {track!r}; expected one of {sorted(TRACK_SCHEMAS)}")
    return match_dir(data_dir, "tracks", match_id, create=create_dir) / f"{track}.parquet"


def manifest_path(data_dir: Path, match_id: int, create_dir: bool = False) -> Path:
    return match_dir(data_dir, "tracks", match_id, create=create_dir) / MANIFEST_NAME


def chunk_path(data_dir: Path, match_id: int, track: str, chunk_index: int, create_dir: bool = False) -> Path:
    """Checkpoint file of one processing chunk, e.g. data/tracks/7/chunks/ball/00012.parquet."""
    if track not in TRACK_SCHEMAS:
        raise ValueError(f"Unknown track {track!r}; expected one of {sorted(TRACK_SCHEMAS)}")
    if chunk_index < 0:
        raise ValueError(f"chunk_index must be >= 0, got {chunk_index}")
    folder = match_dir(data_dir, "tracks", match_id) / "chunks" / track
    if create_dir:
        folder.mkdir(parents=True, exist_ok=True)
    return folder / f"{chunk_index:05d}.parquet"


def delete_match_files(data_dir: Path, match_id: int) -> None:
    """Remove every stored file of a match (used when a match is deleted)."""
    for area in AREAS:
        shutil.rmtree(match_dir(data_dir, area, match_id), ignore_errors=True)
