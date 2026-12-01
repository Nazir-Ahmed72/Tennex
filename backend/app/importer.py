"""Import a data/tracks/<id> folder processed elsewhere (Colab) into a match (refinement 1).

CPU processing takes hours, so heavy runs go to Colab. Its output folder is checked against the
contracts (every track through read_track, manifest, events and game states), copied into
data/tracks/<match_id>/, renumbered to this match, and loaded into the database exactly like a
worker run. Runs in the web environment: no model libraries are needed.
"""

from __future__ import annotations

import logging
import shutil
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import Settings
from app.contracts.events import Event, GateRejection
from app.contracts.game_state import GameState
from app.contracts.manifest import RunManifest, StageName, StageStatus, load_manifest, save_manifest
from app.contracts.tracks import TRACK_SCHEMAS, read_track
from app.db.models import Job, JobStatus, Match, MatchStatus
from app.jobs import active_job
from app.results import apply_video_info, load_results, read_jsonl
from app.storage import (
    EVENTS_NAME,
    GAME_STATES_NAME,
    GATE_REJECTIONS_NAME,
    MANIFEST_NAME,
    match_dir,
    set_aside,
)

logger = logging.getLogger(__name__)

IMPORTED_STAGE = "imported"  # jobs.stage of an import, so the history shows where results came from
# A Colab run of a different file than the uploaded one would give results that do not fit the
# video; warn when the frame counts differ by more than this share.
FRAME_COUNT_TOLERANCE = 0.02
DUPLICATE_EVENTS_MESSAGE = "These events are already loaded for another match; import each run once"
REQUIRED_STAGES = (StageName.FRAMES, StageName.BALL, StageName.COURT, StageName.PLAYERS, StageName.EVENTS)


class TrackImportError(ValueError):
    """The folder cannot be imported; the message says why."""


@dataclass
class ImportSummary:
    match_id: int
    events: int
    states: int
    warnings: list[str] = field(default_factory=list)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def validate_folder(source: Path) -> RunManifest:
    """Every file the app reads must be present and match its contract."""
    if not (source / MANIFEST_NAME).is_file():
        raise TrackImportError(f"{source} has no {MANIFEST_NAME}; is it a data/tracks/<id> folder?")
    manifest = load_manifest(source / MANIFEST_NAME)
    for track in TRACK_SCHEMAS:
        path = source / f"{track}.parquet"
        if not path.is_file():
            raise TrackImportError(f"{path.name} is missing; the {track} stage has not finished")
        try:
            read_track(path, track)
        except ValueError as exc:
            raise TrackImportError(f"{path.name} does not match the tracks contract: {exc}") from exc
    for name, model in ((EVENTS_NAME, Event), (GAME_STATES_NAME, GameState)):
        if not (source / name).is_file():
            raise TrackImportError(f"{name} is missing; run scripts/run_events.py on that machine first")
        try:
            read_jsonl(source / name, model)
        except ValueError as exc:
            raise TrackImportError(str(exc)) from exc
    return manifest


def _renumber_jsonl(path: Path, model: type, match_id: int) -> None:
    """Results carry the match id of the machine that made them; give them this match's id."""
    if not path.exists():
        return
    rows = [r.model_copy(update={"match_id": match_id}) for r in read_jsonl(path, model)]
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8")
    tmp.replace(path)


def _expected_frames(match: Match) -> int | None:
    if match.frame_count:
        return match.frame_count
    return round(match.duration_s * match.fps) if match.duration_s and match.fps else None


def _adopt_folder(match: Match, dest: Path) -> list[str]:
    """Rewrite the copied manifest and results for this match; returns warnings."""
    warnings = []
    manifest = load_manifest(dest / MANIFEST_NAME)
    manifest.match_id = match.id
    if match.video_path:
        expected = _expected_frames(match)
        got = manifest.video.frame_count
        if expected and abs(got - expected) > FRAME_COUNT_TOLERANCE * expected:
            warnings.append(f"the imported run has {got} frames, the uploaded video about {expected}: "
                            "check that both are the same video")
        manifest.video.path = match.video_path  # overlays and replays read the uploaded copy
    for stage in REQUIRED_STAGES:
        st = manifest.stages.get(stage)
        if st is None or st.status != StageStatus.DONE:
            warnings.append(f"the manifest does not record the {stage.value} stage as done")
    save_manifest(manifest, dest / MANIFEST_NAME)
    _renumber_jsonl(dest / EVENTS_NAME, Event, match.id)
    _renumber_jsonl(dest / GAME_STATES_NAME, GameState, match.id)
    _renumber_jsonl(dest / GATE_REJECTIONS_NAME, GateRejection, match.id)
    return warnings


def _close_jobs(db: Session, match: Match) -> None:
    """A queued job is done by the import; with no job, one is recorded for the history."""
    job = active_job(db, match.id) or Job(match_id=match.id)
    db.add(job)
    job.status, job.stage, job.progress = JobStatus.DONE.value, IMPORTED_STAGE, 1.0
    job.started_at, job.finished_at, job.error = job.started_at or _now(), _now(), None


def import_folder(settings: Settings, db: Session, match: Match, source: Path) -> ImportSummary:
    """Check `source`, copy it into data/tracks/<id>/ and load the results; the match becomes
    Completed. Does not touch jobs and does not commit: the caller decides both.

    Used by import_match (command line) and by the sync agent for Colab results (Phase 4b).
    Chunk checkpoints are not copied: they only matter to the machine that made them.
    """
    source = source.resolve()
    validate_folder(source)
    dest = match_dir(settings.data_dir, "tracks", match.id)
    if source != dest.resolve():
        moved = set_aside(settings.data_dir, "tracks", match.id)
        if moved:
            logger.info("Existing tracks of match %s moved to %s", match.id, moved)
        shutil.copytree(source, dest, ignore=shutil.ignore_patterns("chunks", "*.tmp"))
    warnings = _adopt_folder(match, dest)

    events, states = load_results(db, settings.data_dir, match.id)
    apply_video_info(match, load_manifest(dest / MANIFEST_NAME))
    match.status, match.progress, match.error_message = MatchStatus.COMPLETED.value, 1.0, None
    for w in warnings:
        logger.warning("Match %s import: %s", match.id, w)
    return ImportSummary(match_id=match.id, events=events, states=states, warnings=warnings)


def import_match(settings: Settings, db: Session, match_id: int, source: Path) -> ImportSummary:
    """Command-line import (scripts/import_tracks.py): import the folder and close the queued job."""
    match = db.get(Match, match_id)
    if match is None:
        raise TrackImportError(f"Match {match_id} does not exist; upload its video in the app first")
    job = active_job(db, match_id)
    if job is not None and job.status == JobStatus.RUNNING.value:
        raise TrackImportError(f"Match {match_id} is being processed (job {job.id}); wait or stop the worker first")

    try:
        summary = import_folder(settings, db, match, source)
        _close_jobs(db, match)
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise TrackImportError(DUPLICATE_EVENTS_MESSAGE) from exc
    return summary
