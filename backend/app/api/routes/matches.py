"""Match upload, listing, deletion, results and video streaming (SRS Module 9; FR5, FR6, FR22.7-FR22.10,
SEC-1, SEC-10).

Every endpoint that takes a match id gets the match through OwnedMatch (owner or admin, others
get 404). Only /public needs no sign-in. The two video files also accept a media token in the URL
(MediaMatch), because a browser <video> element cannot send the login header (CI-6).
"""

from __future__ import annotations

import logging
import shutil
from datetime import date
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Form, Query, Request, Response, UploadFile, status
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.deps import AppSettings, CurrentUser, DbSession, MediaMatch, OwnedMatch
from app.api.errors import api_error
from app.api.match_views import search, to_match_out
from app.api.schemas import GameStateOut, MatchOut, MediaTokenOut, OverlayStatusOut, PublicMatchOut
from app.config import Settings
from app.contracts.events import Event
from app.db.models import (
    EventRow,
    GameStateRow,
    JobRunner,
    JobStatus,
    Match,
    MatchRound,
    MatchStatus,
    SourceType,
    Surface,
    Tournament,
    User,
    UserRole,
    Visibility,
)
from app.db.records import row_to_event, row_to_state
from app.exchange import request_cancel
from app.jobs import active_job, fail_job, queue_job, start_worker_if_idle
from app.media import InvalidVideo, inspect_video
from app.overlay import OverlayState, can_render, overlay_status, start_render
from app.security import MEDIA_TOKEN_MINUTES, create_media_token
from app.storage import delete_match_files, match_dir, overlay_path, raw_video_path, set_aside_leftovers

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/matches", tags=["matches"])

# SEC-10, FR6.1: MP4 only, at most 4 GB.
ALLOWED_EXTENSIONS = (".mp4",)
MAX_UPLOAD_BYTES = 4 * 1024**3
# The multipart body is a little larger than the file (form fields, boundaries).
MULTIPART_OVERHEAD_BYTES = 1024**2
COPY_CHUNK_BYTES = 1024**2  # the upload is copied 1 MB at a time, never held in memory
PLAYER_NAME_MIN, PLAYER_NAME_MAX = 2, 60  # FR6.2
VALID_BEST_OF = (3, 5)
VIDEO_MEDIA_TYPE = "video/mp4"


def _field_error(field: str, message: str) -> Exception:
    """Same idea as FastAPI's 422: the response names the field (FR6.5, USE-3)."""
    return api_error(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_field", message, field=field)


def _too_large() -> Exception:
    return api_error(status.HTTP_413_CONTENT_TOO_LARGE, "file_too_large",
                     f"The video is larger than {MAX_UPLOAD_BYTES // 1024**3} GB", field="video")


# ---------------------------------------------------------------- upload


def _check_tournament(db: Session, user: User, tournament_id: int | None, round_: MatchRound | None) -> None:
    """FR6.3: only organizers assign a tournament, and only their own; admins may assign any."""
    if tournament_id is None:
        if round_ is not None:
            raise _field_error("round", "A round can only be set together with a tournament")
        return
    if user.role not in (UserRole.ORGANIZER.value, UserRole.ADMIN.value):
        raise _field_error("tournament_id", "Only tournament organizers can assign a tournament")
    tournament = db.get(Tournament, tournament_id)
    if tournament is None or (user.role != UserRole.ADMIN.value and tournament.organizer_id != user.id):
        raise _field_error("tournament_id", "Choose one of your own tournaments")


def _save_upload(upload: UploadFile, dest: Path) -> int:
    """Copy the upload to dest in chunks; stop as soon as it passes the size limit."""
    written = 0
    with dest.open("wb") as out:
        while chunk := upload.file.read(COPY_CHUNK_BYTES):
            written += len(chunk)
            if written > MAX_UPLOAD_BYTES:
                raise _too_large()
            out.write(chunk)
    if written == 0:
        raise _field_error("video", "The video file is empty")
    return written


def _store_video(settings: Settings, match: Match, upload: UploadFile) -> None:
    """Write the file next to the match, check that OpenCV can decode it, then fill the metadata.
    The file is written under a temporary name so a half-written upload is never mistaken for a video."""
    dest = raw_video_path(settings.data_dir, match.id, create_dir=True)
    partial = dest.with_suffix(".part")
    _save_upload(upload, partial)
    try:
        check = inspect_video(partial)
    except InvalidVideo as exc:
        raise _field_error("video", f"{exc}. Upload an MP4 video") from None
    partial.replace(dest)
    match.video_path = dest.relative_to(settings.data_dir).as_posix()
    match.fps, match.width, match.height, match.duration_s = check.fps, check.width, check.height, check.duration_s


@router.post("", response_model=MatchOut, status_code=status.HTTP_201_CREATED)
def upload_match(
    request: Request,
    user: CurrentUser,
    db: DbSession,
    settings: AppSettings,
    video: UploadFile,
    player1_name: Annotated[str, Form(min_length=PLAYER_NAME_MIN, max_length=PLAYER_NAME_MAX)],
    player2_name: Annotated[str, Form(min_length=PLAYER_NAME_MIN, max_length=PLAYER_NAME_MAX)],
    title: Annotated[str | None, Form(max_length=200)] = None,
    surface: Annotated[Surface | None, Form()] = None,
    best_of: Annotated[int, Form()] = 3,
    tournament_id: Annotated[int | None, Form()] = None,
    round: Annotated[MatchRound | None, Form()] = None,  # noqa: A002 (the SRS field name)
    match_date: Annotated[date | None, Form()] = None,
) -> Match:
    """FR6.1-FR6.6: store the video, register its metadata and queue it for processing."""
    if int(request.headers.get("content-length") or 0) > MAX_UPLOAD_BYTES + MULTIPART_OVERHEAD_BYTES:
        raise _too_large()  # refuse before reading a byte of a file that is far too big
    if Path(video.filename or "").suffix.lower() not in ALLOWED_EXTENSIONS:
        raise _field_error("video", "Only MP4 videos can be uploaded")
    p1, p2 = player1_name.strip(), player2_name.strip()
    for field, name in (("player1_name", p1), ("player2_name", p2)):
        if len(name) < PLAYER_NAME_MIN:
            raise _field_error(field, f"Enter a name of {PLAYER_NAME_MIN}-{PLAYER_NAME_MAX} characters")
    if best_of not in VALID_BEST_OF:
        raise _field_error("best_of", "best_of must be 3 or 5")
    if match_date is not None and match_date > date.today():
        raise _field_error("match_date", "The match date cannot be in the future")  # FR6.4
    _check_tournament(db, user, tournament_id, round)

    match = Match(
        title=(title or "").strip() or f"{p1} vs {p2}",
        source_type=SourceType.UPLOAD.value,
        source_uri=(video.filename or "")[:1000],
        status=MatchStatus.REGISTERED.value,
        owner_id=user.id,
        visibility=Visibility.PRIVATE.value,  # uploads are always private (FR22.8)
        tournament_id=tournament_id,
        round=round.value if round else None,
        match_date=match_date,
        player1_name=p1,
        player2_name=p2,
        surface=surface.value if surface else None,
        best_of=best_of,
    )
    db.add(match)
    db.flush()  # assigns the id the files are stored under
    moved = set_aside_leftovers(settings.data_dir, match.id)
    if moved:
        logger.warning("Match %s: moved old folders with the same id to %s", match.id, [str(p) for p in moved])
    try:
        _store_video(settings, match, video)
        queue_job(db, match)
        db.commit()
    except BaseException:
        db.rollback()
        shutil.rmtree(match_dir(settings.data_dir, "raw", match.id), ignore_errors=True)
        raise
    logger.info("User %s uploaded match %s (%s)", user.id, match.id, match.source_uri)
    start_worker_if_idle(settings, db)
    return match


# ---------------------------------------------------------------- lists


Order = Literal["newest", "oldest"]


@router.get("/public", response_model=list[PublicMatchOut])
def list_public_matches(db: DbSession, q: str | None = None, order: Order = "newest") -> list[Match]:
    """FR3.1-FR3.3, FR22.9: published matches for everyone, no sign-in; sorted by publish date."""
    stmt = select(Match).where(Match.visibility == Visibility.PUBLIC.value)
    published = func.coalesce(Match.published_at, Match.created_at)
    keys = (published.desc(), Match.id.desc()) if order == "newest" else (published.asc(), Match.id.asc())
    return list(db.scalars(search(stmt, q).order_by(*keys)))


def _public_match(db: DbSession, match_id: int) -> Match:
    """A published match; anything else (private, missing) is the same 404 (FR22.8, FR22.9)."""
    match = db.get(Match, match_id)
    if match is None or match.visibility != Visibility.PUBLIC.value:
        raise api_error(status.HTTP_404_NOT_FOUND, "match_not_found", "Match not found")
    return match


@router.get("/public/{match_id}", response_model=PublicMatchOut)
def get_public_match(match_id: int, db: DbSession) -> Match:
    """FR3.5, FR4: open a published match without signing in (read-only, FR4.6)."""
    return _public_match(db, match_id)


@router.get("/public/{match_id}/overlay/status", response_model=OverlayStatusOut)
def get_public_overlay_status(match_id: int, db: DbSession, settings: AppSettings) -> OverlayStatusOut:
    match = _public_match(db, match_id)
    state, _ = overlay_status(settings, match.id)
    return OverlayStatusOut(state=state.value, message=None, can_render=False)  # viewers never start renders


@router.get("/public/{match_id}/overlay")
def get_public_overlay(match_id: int, db: DbSession, settings: AppSettings) -> FileResponse:
    """FR4.1: the processed video of a published match, for anyone (HTTP Range for seeking)."""
    match = _public_match(db, match_id)
    return _file_or_404(overlay_path(settings.data_dir, match.id), settings.data_dir, "overlay")


@router.get("", response_model=list[MatchOut])
def list_matches(user: CurrentUser, db: DbSession, q: str | None = None,
                 status_filter: Annotated[MatchStatus | None, Query(alias="status")] = None,
                 order: Order = "newest",
                 mine: Annotated[bool, Query(description="administrators: only their own uploads")] = False,
                 ) -> list[MatchOut]:
    """FR5.1-FR5.3, FR6.8: a user sees only their own matches; an administrator sees all (All
    Matches, UI-2) unless `mine` is set (My Matches). Search, status filter, newest or oldest first."""
    stmt = select(Match)
    is_admin = user.role == UserRole.ADMIN.value
    if not is_admin or mine:
        stmt = stmt.where(Match.owner_id == user.id)
    if status_filter is not None:
        stmt = stmt.where(Match.status == status_filter.value)
    keys = (Match.created_at.desc(), Match.id.desc()) if order == "newest" else (Match.created_at.asc(), Match.id.asc())
    return to_match_out(db, db.scalars(search(stmt, q).order_by(*keys)), with_owner=is_admin)


# ---------------------------------------------------------------- one match


@router.get("/{match_id}", response_model=MatchOut)
def get_match(match: OwnedMatch, user: CurrentUser, db: DbSession) -> MatchOut:
    """FR22.7: the owner or an administrator gets the match; anyone else gets 404 (FR22.8)."""
    return to_match_out(db, [match], with_owner=user.role == UserRole.ADMIN.value)[0]


@router.delete("/{match_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_match(match: OwnedMatch, user: CurrentUser, db: DbSession, settings: AppSettings) -> Response:
    """Remove the match, its jobs, events and states (database cascade) and all its files.

    A match being processed on this PC cannot be deleted: the worker is still writing its
    files. A match on Colab can: Colab is asked to stop and the sync agent removes its folder.
    """
    job = active_job(db, match.id)
    if job is not None and job.status == JobStatus.RUNNING.value:
        if job.runner != JobRunner.COLAB.value:
            raise api_error(status.HTTP_409_CONFLICT, "match_processing",
                            "This match is being processed. Delete it after processing ends")
        if settings.exchange_dir is not None:
            request_cancel(settings.exchange_dir, match.id)
    match_id = match.id
    db.delete(match)
    db.commit()
    delete_match_files(settings.data_dir, match_id)
    logger.info("User %s deleted match %s", user.id, match_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{match_id}/retry", response_model=MatchOut)
def retry_match(match: OwnedMatch, db: DbSession, settings: AppSettings) -> Match:
    """FR17.16: queue a failed match again. Finished stages are kept, so it resumes where it stopped."""
    if match.status != MatchStatus.FAILED.value or active_job(db, match.id) is not None:
        raise api_error(status.HTTP_409_CONFLICT, "not_failed", "Only a failed match can be processed again")
    queue_job(db, match)
    db.commit()
    start_worker_if_idle(settings, db)
    db.refresh(match)
    return match


@router.post("/{match_id}/process_locally", response_model=MatchOut)
def process_locally(match: OwnedMatch, db: DbSession, settings: AppSettings) -> Match:
    """Phase 4b: "process on this PC instead" for a match that is queued for, or running on, Colab
    (e.g. when Colab is unavailable), or a failed match. Colab is asked to stop; the match starts
    again from the beginning on this PC, because Colab's partial work is on Drive, not here."""
    job = active_job(db, match.id)
    if job is not None and job.status == JobStatus.QUEUED.value and job.runner != JobRunner.COLAB.value:
        job.runner = JobRunner.LOCAL.value  # not started yet: just pin it to this PC
    elif job is not None and job.runner == JobRunner.COLAB.value:
        if settings.exchange_dir is not None:
            request_cancel(settings.exchange_dir, match.id)
        fail_job(db, job, "Moved to this PC by the user")
        queue_job(db, match, runner=JobRunner.LOCAL)
    elif job is None and match.status == MatchStatus.FAILED.value:
        queue_job(db, match, runner=JobRunner.LOCAL)
    else:
        raise api_error(status.HTTP_409_CONFLICT, "not_movable",
                        "Only a match waiting for or running on Colab, or a failed match, can be moved to this PC")
    db.commit()
    start_worker_if_idle(settings, db)
    db.refresh(match)
    return match


@router.get("/{match_id}/events", response_model=list[Event])
def list_events(match: OwnedMatch, db: DbSession) -> list[Event]:
    """Accepted events in time order. An event replaced by a manual correction (FE-6) is left
    out; the correction appears in its place."""
    rows = list(db.scalars(select(EventRow).where(EventRow.match_id == match.id)
                           .order_by(EventRow.t_ms, EventRow.frame_idx, EventRow.event_id)))
    replaced = {row.supersedes for row in rows if row.supersedes}
    return [row_to_event(row) for row in rows if row.event_id not in replaced]


@router.get("/{match_id}/game_states", response_model=list[GameStateOut])
def list_game_states(match: OwnedMatch, db: DbSession) -> list[GameStateOut]:
    rows = db.scalars(select(GameStateRow).where(GameStateRow.match_id == match.id)
                      .order_by(GameStateRow.t_ms, GameStateRow.id))
    return [GameStateOut(t_ms=row.t_ms, state=row_to_state(row)) for row in rows]


def _file_or_404(path: Path | None, data_dir: Path, what: str) -> FileResponse:
    """Serve a stored file with HTTP Range support (Starlette answers Range with 206), so the
    browser can seek without downloading the whole video (PER-9). The path must stay in DATA_DIR."""
    if path is None or not path.resolve().is_relative_to(data_dir.resolve()) or not path.is_file():
        raise api_error(status.HTTP_404_NOT_FOUND, f"{what}_not_found", f"The {what} is not available yet")
    return FileResponse(path, media_type=VIDEO_MEDIA_TYPE)


@router.get("/{match_id}/video")
def get_video(match: MediaMatch, settings: AppSettings) -> FileResponse:
    path = settings.data_dir / match.video_path if match.video_path else None
    return _file_or_404(path, settings.data_dir, "video")


@router.get("/{match_id}/overlay")
def get_overlay(match: MediaMatch, settings: AppSettings) -> FileResponse:
    return _file_or_404(overlay_path(settings.data_dir, match.id), settings.data_dir, "overlay")


@router.post("/{match_id}/media_token", response_model=MediaTokenOut)
def media_token(match: OwnedMatch, user: CurrentUser, settings: AppSettings) -> MediaTokenOut:
    """CI-6: a token the page puts in the video URL; it opens only this match's video files."""
    token = create_media_token(user.id, match.id, settings.jwt_secret)
    return MediaTokenOut(token=token, expires_in=MEDIA_TOKEN_MINUTES * 60)


@router.get("/{match_id}/overlay/status", response_model=OverlayStatusOut)
def get_overlay_status(match: OwnedMatch, settings: AppSettings) -> OverlayStatusOut:
    state, message = overlay_status(settings, match.id)
    return OverlayStatusOut(state=state.value, message=message, can_render=can_render(settings, match.id))


@router.post("/{match_id}/overlay", response_model=OverlayStatusOut, status_code=status.HTTP_202_ACCEPTED)
def render_overlay(match: OwnedMatch, settings: AppSettings) -> OverlayStatusOut:
    """Make the browser-playable overlay video of a completed match (refinement 6). It is drawn on
    this PC in the background; poll /overlay/status. Asking again while it renders does nothing."""
    if match.status != MatchStatus.COMPLETED.value or not can_render(settings, match.id):
        raise api_error(status.HTTP_409_CONFLICT, "not_processed",
                        "The overlay can be made once the match has been processed")
    try:
        state = start_render(settings, match.id)
    except OSError as exc:
        logger.exception("Could not start the overlay render for match %s", match.id)
        raise api_error(status.HTTP_500_INTERNAL_SERVER_ERROR, "render_not_started",
                        "The overlay video could not be started on this PC") from exc
    message = None if state != OverlayState.FAILED else overlay_status(settings, match.id)[1]
    return OverlayStatusOut(state=state.value, message=message, can_render=True)
