"""Processing manifest: data/tracks/<match_id>/manifest.json.

Records what has been processed, with which model and on which device, and which
chunks are finished. A heavy stage (ball, court, players) processes the video in
chunks of `chunk_size` frames and writes each one to
    data/tracks/<match_id>/chunks/<stage>/<chunk_index:05d>.parquet
then marks the chunk complete here. If Colab disconnects, the stage restarts at
the first chunk not yet marked complete. When all chunks are done they are merged
into <stage>.parquet.
"""

from __future__ import annotations

import enum
import json
import math
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import Field, model_validator

from app.contracts.common import NonNegativeInt, StrictModel, utcnow

# v2 (2026-12-01) added the BOUNCE_RULES and EVENTS stages. v1 manifests (no such stages) still load.
# v3 (2026-12-02, Phase 5) added the PLAY stage. Older manifests (no PLAY stage) still load.
MANIFEST_SCHEMA_VERSION = 3


class StageName(str, enum.Enum):
    FRAMES = "frames"
    BALL = "ball"
    COURT = "court"
    PLAYERS = "players"
    # Stages without their own per-frame track (refinement 2). They are run in one step, not in
    # chunks; total_chunks stays 0 and `output` names the file they write.
    PLAY = "play"  # Phase 5: is_play in frames.parquet, from court and players (app/pipeline/play.py)
    BOUNCE_RULES = "bounce_rules"  # rewrites ball.parquet's is_bounce; model output kept in ball_model.parquet
    EVENTS = "events"  # Modules 6 + 5: events.jsonl, gate_rejections.jsonl, game_states.jsonl


class StageStatus(str, enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class ModelInfo(StrictModel):
    name: str  # e.g. "TrackNet"
    weights: str  # file name inside models/
    version: str | None = None  # git commit or release of the source repository


class VideoInfo(StrictModel):
    path: str  # relative to DATA_DIR
    fps: float = Field(gt=0)
    frame_count: NonNegativeInt
    width: int = Field(gt=0)
    height: int = Field(gt=0)


class StageManifest(StrictModel):
    status: StageStatus = StageStatus.PENDING
    model: ModelInfo | None = None
    device: Literal["cpu", "cuda"] | None = None
    chunk_size: int = Field(default=1000, gt=0)
    total_chunks: NonNegativeInt = 0
    completed_chunks: list[NonNegativeInt] = Field(default_factory=list)
    output: str | None = None  # final merged file name, e.g. "ball.parquet"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: str | None = None

    @model_validator(mode="after")
    def _check_chunks(self) -> StageManifest:
        if any(c >= self.total_chunks for c in self.completed_chunks):
            raise ValueError("completed_chunks contains an index >= total_chunks")
        if len(set(self.completed_chunks)) != len(self.completed_chunks):
            raise ValueError("completed_chunks contains duplicates")
        return self

    def next_chunk(self) -> int | None:
        """Index of the first chunk still to do, or None when every chunk is complete."""
        done = set(self.completed_chunks)
        return next((i for i in range(self.total_chunks) if i not in done), None)

    def mark_chunk_done(self, index: int) -> None:
        if not 0 <= index < self.total_chunks:
            raise ValueError(f"chunk {index} out of range 0..{self.total_chunks - 1}")
        if index not in self.completed_chunks:
            self.completed_chunks = sorted([*self.completed_chunks, index])

    @property
    def progress(self) -> float:
        return len(self.completed_chunks) / self.total_chunks if self.total_chunks else 0.0


def chunk_count(frame_count: int, chunk_size: int) -> int:
    return math.ceil(frame_count / chunk_size) if frame_count > 0 else 0


def chunk_frame_range(index: int, chunk_size: int, frame_count: int) -> tuple[int, int]:
    """[start, end) frame indices covered by a chunk."""
    start = index * chunk_size
    if start >= frame_count:
        raise ValueError(f"chunk {index} starts after the last frame")
    return start, min(start + chunk_size, frame_count)


class RunManifest(StrictModel):
    schema_version: Literal[1, 2, 3] = MANIFEST_SCHEMA_VERSION  # saving always writes the current version
    match_id: int = Field(gt=0)
    video: VideoInfo
    stages: dict[StageName, StageManifest] = Field(default_factory=dict)
    updated_at: datetime = Field(default_factory=utcnow)


def save_manifest(manifest: RunManifest, path: Path) -> None:
    """Write atomically (temp file + rename) so a disconnect never leaves a broken manifest."""
    manifest.updated_at = utcnow()
    manifest.schema_version = MANIFEST_SCHEMA_VERSION  # a loaded v1 manifest is upgraded on save
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(manifest.model_dump_json(indent=2), encoding="utf-8")
    tmp.replace(path)


def load_manifest(path: Path) -> RunManifest:
    return RunManifest.model_validate(json.loads(path.read_text(encoding="utf-8")))
