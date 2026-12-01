"""The Drive exchange folder: how this PC and Google Colab hand a job to each other (Phase 4b).

In colab mode (PROCESSING_MODE=colab, see docs/processing.md) the PC never talks to Colab
directly. Both sides only read and write small files in one Google Drive folder, which Google
Drive for desktop keeps in sync with the PC:

    on the PC:   EXCHANGE_DIR            e.g. G:\\My Drive\\Tennex_gpu
    on Colab:    /content/drive/MyDrive/Tennex_gpu

Layout inside that folder:

    models/                          the 4 model weight files (copied there once by you)
    jobs/match_<id>/                 one folder per match
        data/raw/<id>/video.mp4      PC -> Colab   the video to process
        job.json                     PC -> Colab   "please process this match" (JobTicket)
        claimed.json                 Colab -> PC   "I have started it" (Claim)
        progress.json                Colab -> PC   current stage and progress (Progress)
        done.json                    Colab -> PC   finished: ok or the error, plus the result files (Done)
        cancel                       PC -> Colab   "stop, this job is not needed any more"
        data/tracks/<id>/            Colab -> PC   the results, same layout as data/tracks on the PC
        logs/                        Colab -> PC   Colab's log of the run

Three rules keep this safe:

1. Each file has exactly one writer (the arrow above), so the two sides never overwrite each
   other's files.
2. Google Drive uploads and downloads files in any order. So the reader never trusts that a
   file is complete just because it exists: job.json records the video's size and done.json
   records the size of every result file, and the reader waits until the sizes match.
3. Files are written to a temporary name and then renamed, so a reader never sees half a file.

This module only reads and writes files: no database, no model libraries. The PC (app/sync_agent.py)
and Colab (app/colab_worker.py) both use it, so they always agree on the format.
"""

from __future__ import annotations

import json
import logging
import shutil
from datetime import datetime
from pathlib import Path
from typing import Literal, TypeVar

from pydantic import BaseModel, Field, ValidationError

from app.contracts.common import NonNegativeInt, StrictModel, utcnow
from app.storage import raw_video_path

logger = logging.getLogger(__name__)

EXCHANGE_SCHEMA_VERSION = 1

JOBS_DIR = "jobs"
MODELS_DIR = "models"
TICKET_NAME = "job.json"
CLAIM_NAME = "claimed.json"
PROGRESS_NAME = "progress.json"
DONE_NAME = "done.json"
CANCEL_NAME = "cancel"
# Status files of one attempt. They are removed when a match is sent again (retry), so the new
# attempt never reads the old attempt's answer. The data/ folder is kept: Colab resumes from the
# chunks it already finished.
ATTEMPT_FILES = (CLAIM_NAME, PROGRESS_NAME, DONE_NAME, CANCEL_NAME)
# Chunk checkpoints are only needed by Colab to resume; they are never copied back to the PC.
SKIPPED_RESULT_DIRS = ("chunks",)


# ---------------------------------------------------------------- the files


class JobTicket(StrictModel):
    """job.json: written by the PC after the video is in place."""

    schema_version: Literal[1] = EXCHANGE_SCHEMA_VERSION
    match_id: int = Field(gt=0)
    job_id: int = Field(gt=0)  # the jobs row on the PC; every answer from Colab repeats it
    best_of: Literal[3, 5] = 3
    video_size: NonNegativeInt  # bytes; Colab waits until its copy of the video has this size
    created_at: datetime = Field(default_factory=utcnow)


class Claim(StrictModel):
    """claimed.json: written by Colab when it starts a job."""

    schema_version: Literal[1] = EXCHANGE_SCHEMA_VERSION
    job_id: int = Field(gt=0)
    session: str  # identifies the Colab session, so two open notebooks never run the same job
    claimed_at: datetime = Field(default_factory=utcnow)


class Progress(StrictModel):
    """progress.json: rewritten by Colab while it works (a few times a minute at most)."""

    schema_version: Literal[1] = EXCHANGE_SCHEMA_VERSION
    job_id: int = Field(gt=0)
    session: str
    stage: str  # a StageName value, e.g. "ball"
    progress: float = Field(ge=0.0, le=1.0)  # overall progress of the whole pipeline
    updated_at: datetime = Field(default_factory=utcnow)


class Done(StrictModel):
    """done.json: written by Colab last, when the job ended in any way."""

    schema_version: Literal[1] = EXCHANGE_SCHEMA_VERSION
    job_id: int = Field(gt=0)
    ok: bool
    cancelled: bool = False  # stopped because the PC wrote `cancel`
    error: str | None = None  # shown to the match owner when ok is False (FR17.16)
    stage: str | None = None  # the stage that failed
    # Every result file (path relative to data/tracks/<id>/) with its size in bytes. The PC
    # imports only when all of them have arrived with exactly these sizes.
    files: dict[str, NonNegativeInt] = Field(default_factory=dict)
    finished_at: datetime = Field(default_factory=utcnow)


# ---------------------------------------------------------------- paths


def jobs_root(exchange_dir: Path) -> Path:
    return exchange_dir / JOBS_DIR


def job_dir(exchange_dir: Path, match_id: int) -> Path:
    """jobs/match_<id>/: one folder per match, reused when the match is sent again."""
    return jobs_root(exchange_dir) / f"match_{match_id}"


def job_data_dir(exchange_dir: Path, match_id: int) -> Path:
    """Colab runs the pipeline with DATA_DIR set to this folder."""
    return job_dir(exchange_dir, match_id) / "data"


def job_video_path(exchange_dir: Path, match_id: int) -> Path:
    """Where the PC puts the video: the same place ingestion would copy it to, so Colab never
    makes a second copy on Drive."""
    return raw_video_path(job_data_dir(exchange_dir, match_id), match_id)


def job_results_dir(exchange_dir: Path, match_id: int) -> Path:
    """data/tracks/<id>/ inside the job folder: what the PC imports."""
    return job_data_dir(exchange_dir, match_id) / "tracks" / str(match_id)


def match_id_of(folder: Path) -> int | None:
    """match_7 -> 7; anything else -> None."""
    prefix = "match_"
    if folder.is_dir() and folder.name.startswith(prefix) and folder.name[len(prefix):].isdigit():
        return int(folder.name[len(prefix):])
    return None


def job_folders(exchange_dir: Path) -> list[Path]:
    root = jobs_root(exchange_dir)
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if match_id_of(p) is not None)


# ---------------------------------------------------------------- reading and writing


Model = TypeVar("Model", bound=BaseModel)


def write_json(path: Path, model: BaseModel) -> None:
    """Write to a temporary name, then rename: a reader never sees half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(model.model_dump_json(indent=1), encoding="utf-8")
    tmp.replace(path)


def read_json(path: Path, model: type[Model]) -> Model | None:
    """The file as `model`, or None when it is missing or not readable yet.

    A file that is still being synced can be empty or cut off; that is "not there yet", not an
    error, so the caller simply tries again on its next round.
    """
    try:
        return model.model_validate(json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, ValidationError) as exc:
        logger.debug("Exchange file %s not readable yet: %s", path, exc)
        return None


def copy_file_atomic(source: Path, dest: Path) -> None:
    """Copy under a temporary name, then rename (used for the video)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    shutil.copyfile(source, tmp)
    tmp.replace(dest)


def clear_attempt(folder: Path) -> None:
    """Remove the status files of an earlier attempt before the match is sent again."""
    for name in ATTEMPT_FILES:
        (folder / name).unlink(missing_ok=True)


def request_cancel(exchange_dir: Path, match_id: int) -> None:
    """Ask Colab to stop this match. Colab checks for the file between steps."""
    folder = job_dir(exchange_dir, match_id)
    if folder.is_dir():
        (folder / CANCEL_NAME).write_text("cancelled by the PC\n", encoding="utf-8")


def cancel_requested(exchange_dir: Path, match_id: int) -> bool:
    return (job_dir(exchange_dir, match_id) / CANCEL_NAME).exists()


# ---------------------------------------------------------------- result files


def list_result_files(results_dir: Path) -> dict[str, int]:
    """Every result file with its size, as recorded in done.json (chunk checkpoints left out)."""
    files = {}
    for path in sorted(results_dir.rglob("*")):
        rel = path.relative_to(results_dir)
        if path.is_file() and rel.parts[0] not in SKIPPED_RESULT_DIRS and not path.name.endswith(".tmp"):
            files[rel.as_posix()] = path.stat().st_size
    return files


def missing_result_files(results_dir: Path, files: dict[str, int]) -> list[str]:
    """Result files that have not arrived yet (absent, or not at their final size)."""
    missing = []
    for rel, size in files.items():
        path = results_dir / rel
        try:
            if path.stat().st_size != size:
                missing.append(rel)
        except OSError:
            missing.append(rel)
    return missing
