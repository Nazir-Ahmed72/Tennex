"""ORM models.

Tables (migration that created them):
    matches        0001, extended in 0002 (owner, visibility, tournament, players, surface, ...)
    users          0002  accounts and roles (SRS Module 9 FE-11, FE-12, FE-17; FR22; SEC-3..5)
    tournaments    0002  organizer tournaments (FR6.3)
    jobs           0002  one processing run of a match (FR17.1, FR17.16); runner added in 0003
    events         0002  accepted Module 6 events (contracts/events.Event)
    game_states    0002  Module 5 states after every score change (contracts/game_state.GameState)
    settings       0002  key/value configuration, e.g. engine thresholds (FR16.2)

Every enum is stored as plain text (like MatchStatus) so the schema is the same on SQLite and
PostgreSQL and new values never need an ALTER TYPE.
"""

from __future__ import annotations

import enum
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base

EMAIL_MAX_LEN = 254  # RFC 5321 limit for a full address
USERNAME_MAX_LEN = 50
NAME_MAX_LEN = 200
EVENT_ID_MAX_LEN = 64  # uuid4().hex is 32; room for imported ids


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


# ---------------------------------------------------------------- enums


class MatchStatus(str, enum.Enum):
    """Life cycle of a match. Stored as plain text so it works on any database."""

    REGISTERED = "registered"  # record created, video not yet checked
    QUEUED = "queued"  # waiting for processing
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class SourceType(str, enum.Enum):
    UPLOAD = "upload"
    PATH = "path"
    YOUTUBE = "youtube"


class UserRole(str, enum.Enum):
    """Account types from SRS Table 2.1. ADMIN is never chosen at sign-up (FR2.2, FR22.14)."""

    GENERAL = "general"
    COACH = "coach"
    BROADCASTER = "broadcaster"
    ORGANIZER = "organizer"
    ADMIN = "admin"


class UserStatus(str, enum.Enum):
    """Only ACTIVE accounts can sign in (FR1.3, FR22.5, SEC-3)."""

    PENDING = "pending"
    ACTIVE = "active"
    REJECTED = "rejected"
    DEACTIVATED = "deactivated"


class Visibility(str, enum.Enum):
    """Uploads are always private; only an administrator publishes a match (FR22.8, FR22.9)."""

    PRIVATE = "private"
    PUBLIC = "public"


class Surface(str, enum.Enum):
    HARD = "hard"
    CLAY = "clay"
    GRASS = "grass"


class MatchRound(str, enum.Enum):
    """Rounds an organizer can assign (FR6.3)."""

    R32 = "r32"
    R16 = "r16"
    QUARTER_FINAL = "qf"
    SEMI_FINAL = "sf"
    FINAL = "final"
    OTHER = "other"


class JobStatus(str, enum.Enum):
    QUEUED = "queued"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class JobRunner(str, enum.Enum):
    """Where a job is processed (docs/processing.md). Set when the job starts, from
    PROCESSING_MODE, or earlier when the user asks for a specific place ("process on this PC")."""

    LOCAL = "local"  # scripts/worker.py on this PC
    COLAB = "colab"  # Google Colab through the Drive exchange folder


# ---------------------------------------------------------------- tables


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    # Stored lower-case by the API so uniqueness is case-insensitive on every database.
    email: Mapped[str] = mapped_column(String(EMAIL_MAX_LEN), unique=True)
    username: Mapped[str] = mapped_column(String(USERNAME_MAX_LEN), unique=True)
    password_hash: Mapped[str] = mapped_column(String(100))  # bcrypt only, never the password (SEC-4)
    full_name: Mapped[str] = mapped_column(String(NAME_MAX_LEN))
    organisation: Mapped[str | None] = mapped_column(String(NAME_MAX_LEN), nullable=True)
    role: Mapped[str] = mapped_column(String(20), default=UserRole.GENERAL.value)
    status: Mapped[str] = mapped_column(String(20), default=UserStatus.PENDING.value, index=True)

    # Lockout after repeated wrong passwords (SEC-5, FR22.3, FR22.4).
    failed_login_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    # Who decided the registration and when (FR14.2, FR14.3). SET NULL keeps the record if that
    # admin account is ever removed from the database by hand.
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    rejected_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True
    )

    def __repr__(self) -> str:
        return f"<User id={self.id} email={self.email!r} role={self.role} status={self.status}>"


class Tournament(Base):
    """A Tournament Organizer's tournament (FR13). Private to the organizer who created it."""

    __tablename__ = "tournaments"
    # FR13.2: tournament names are unique per organizer (migration 0004).
    __table_args__ = (UniqueConstraint("organizer_id", "name", name="uq_tournaments_organizer_id_name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    organizer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    name: Mapped[str] = mapped_column(String(NAME_MAX_LEN))
    start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    end_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    venue: Mapped[str | None] = mapped_column(String(NAME_MAX_LEN), nullable=True)  # FR13.2, migration 0004
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    def __repr__(self) -> str:
        return f"<Tournament id={self.id} name={self.name!r}>"


class Match(Base):
    __tablename__ = "matches"
    __table_args__ = (CheckConstraint("best_of IN (3, 5)", name="best_of"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    title: Mapped[str] = mapped_column(String(200))
    source_type: Mapped[str] = mapped_column(String(20), default=SourceType.UPLOAD.value)
    # Where the video came from (original file name, path or URL).
    source_uri: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    # Where the video is stored locally, relative to DATA_DIR.
    video_path: Mapped[str | None] = mapped_column(String(1000), nullable=True)

    status: Mapped[str] = mapped_column(String(20), default=MatchStatus.REGISTERED.value, index=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)  # 0.0 .. 1.0
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    # Video metadata (filled by Module 1).
    duration_s: Mapped[float | None] = mapped_column(Float, nullable=True)
    fps: Mapped[float | None] = mapped_column(Float, nullable=True)
    width: Mapped[int | None] = mapped_column(Integer, nullable=True)
    height: Mapped[int | None] = mapped_column(Integer, nullable=True)
    frame_count: Mapped[int | None] = mapped_column(Integer, nullable=True)

    # Ownership and access (SEC-1). Nullable only because rows created before 0002 have no owner;
    # the API always sets it.
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    visibility: Mapped[str] = mapped_column(
        String(20), default=Visibility.PRIVATE.value, server_default=Visibility.PRIVATE.value
    )
    # When an administrator published it (FR15.3); the public list shows and sorts by it (FR3.1,
    # FR3.3). Migration 0004.
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Upload form fields (FR6.3, FR6.4). A deleted tournament leaves its matches in place.
    tournament_id: Mapped[int | None] = mapped_column(
        ForeignKey("tournaments.id", ondelete="SET NULL"), nullable=True, index=True
    )
    round: Mapped[str | None] = mapped_column(String(20), nullable=True)
    match_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    player1_name: Mapped[str | None] = mapped_column(String(NAME_MAX_LEN), nullable=True)
    player2_name: Mapped[str | None] = mapped_column(String(NAME_MAX_LEN), nullable=True)
    surface: Mapped[str | None] = mapped_column(String(20), nullable=True)
    best_of: Mapped[int] = mapped_column(Integer, default=3, server_default="3")

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    def __repr__(self) -> str:
        return f"<Match id={self.id} title={self.title!r} status={self.status}>"


class Job(Base):
    """One processing run of a match. The API creates it, the worker updates it (refinement 1)."""

    __tablename__ = "jobs"
    __table_args__ = (CheckConstraint("progress >= 0 AND progress <= 1", name="progress_range"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"), index=True)
    stage: Mapped[str | None] = mapped_column(String(30), nullable=True)  # current StageName value
    status: Mapped[str] = mapped_column(String(20), default=JobStatus.QUEUED.value, index=True)
    # JobRunner value; None while queued and not yet assigned (added in migration 0003).
    runner: Mapped[str | None] = mapped_column(String(10), nullable=True)
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)  # shown to the owner (FR17.16)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    def __repr__(self) -> str:
        return f"<Job id={self.id} match={self.match_id} status={self.status} stage={self.stage}>"


class EventRow(Base):
    """An Event contract stored for querying. Columns hold what the API filters or sorts on;
    `data` holds every other Event field so the contract round-trips without loss."""

    __tablename__ = "events"
    __table_args__ = (Index("ix_events_match_id_t_ms", "match_id", "t_ms"),)

    event_id: Mapped[str] = mapped_column(String(EVENT_ID_MAX_LEN), primary_key=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    type: Mapped[str] = mapped_column(String(30))
    frame_idx: Mapped[int] = mapped_column(Integer)
    t_ms: Mapped[int] = mapped_column(Integer)
    player_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    ends_point: Mapped[bool] = mapped_column(Boolean, default=False)
    point_winner: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source: Mapped[str] = mapped_column(String(20))
    # Not a foreign key: a manual correction may arrive before (or without) the row it replaces.
    supersedes: Mapped[str | None] = mapped_column(String(EVENT_ID_MAX_LEN), nullable=True, index=True)
    data: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    def __repr__(self) -> str:
        return f"<EventRow {self.event_id} match={self.match_id} type={self.type} t_ms={self.t_ms}>"


class GameStateRow(Base):
    """A GameState contract after each score change; `state` is the whole contract as JSON."""

    __tablename__ = "game_states"
    __table_args__ = (Index("ix_game_states_match_id_t_ms", "match_id", "t_ms"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    match_id: Mapped[int] = mapped_column(ForeignKey("matches.id", ondelete="CASCADE"))
    after_event_id: Mapped[str | None] = mapped_column(String(EVENT_ID_MAX_LEN), nullable=True)
    t_ms: Mapped[int] = mapped_column(Integer)
    state: Mapped[dict[str, Any]] = mapped_column(JSON)

    def __repr__(self) -> str:
        return f"<GameStateRow id={self.id} match={self.match_id} t_ms={self.t_ms}>"


class Setting(Base):
    """Key/value configuration editable at run time (e.g. engine thresholds, FR16.2)."""

    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(100), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    def __repr__(self) -> str:
        return f"<Setting {self.key}>"
