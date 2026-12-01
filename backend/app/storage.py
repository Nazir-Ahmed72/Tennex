"""Standard file locations for each match.

Every module uses these helpers instead of building paths by hand, so the
layout below is the only place the folder structure is defined:

    data/raw/<match_id>/            original video
    data/tracks/<match_id>/         Parquet tracks + manifest.json (see contracts/)
    data/media/<match_id>/          generated audio, highlights, reports, tracks_overlay.mp4
    data/orphans/                   folders set aside because their id was reused (set_aside_leftovers)
"""

from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from app.contracts.tracks import TRACK_SCHEMAS

AREAS = ("raw", "tracks", "media")
MANIFEST_NAME = "manifest.json"
# Module 5 + 6 results, next to the tracks in data/tracks/<id>/ (contracts/README.md section 2).
EVENTS_NAME = "events.jsonl"
GATE_REJECTIONS_NAME = "gate_rejections.jsonl"
GAME_STATES_NAME = "game_states.jsonl"
RAW_VIDEO_NAME = "video.mp4"
OVERLAY_NAME = "tracks_overlay.mp4"
ORPHANS_DIR = "orphans"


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


def result_path(data_dir: Path, match_id: int, name: str) -> Path:
    """A results file of a match, e.g. result_path(d, 7, EVENTS_NAME) -> data/tracks/7/events.jsonl."""
    if name not in (EVENTS_NAME, GATE_REJECTIONS_NAME, GAME_STATES_NAME):
        raise ValueError(f"Unknown results file {name!r}")
    return match_dir(data_dir, "tracks", match_id) / name


def raw_video_path(data_dir: Path, match_id: int, create_dir: bool = False) -> Path:
    """Where an uploaded video is stored: data/raw/<id>/video.mp4. A fixed name keeps user-supplied
    file names out of paths; the original name is kept in matches.source_uri."""
    return match_dir(data_dir, "raw", match_id, create=create_dir) / RAW_VIDEO_NAME


def overlay_path(data_dir: Path, match_id: int) -> Path:
    """The rendered overlay video, data/media/<id>/tracks_overlay.mp4 (scripts/render_tracks.py)."""
    return match_dir(data_dir, "media", match_id) / OVERLAY_NAME


def set_aside_leftovers(data_dir: Path, match_id: int) -> list[Path]:
    """Move folders that already exist for a new match id into data/orphans/.

    Matches processed from the command line before the database was used have folders under
    ids the database has never issued. Without this, a new upload with the same id would mix its
    files with the old run, and the resume logic would skip stages it never ran. Nothing is
    deleted: the moved folders can still be imported (scripts/import_tracks.py).
    """
    return [moved for area in AREAS if (moved := set_aside(data_dir, area, match_id)) is not None]


def set_aside(data_dir: Path, area: str, match_id: int) -> Path | None:
    """Move one area's folder of a match to data/orphans/<area>_<id>_<UTC time>; None if absent."""
    folder = match_dir(data_dir, area, match_id)
    if not folder.exists():
        return None
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%f")
    target = data_dir / ORPHANS_DIR / f"{area}_{match_id}_{stamp}"
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(folder), str(target))
    return target
