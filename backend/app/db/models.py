"""ORM models.

Module 0 only defines the `matches` table. Each later module adds its own
tables (with an Alembic migration) when it is built.
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone

from sqlalchemy import DateTime, Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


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


class Match(Base):
    __tablename__ = "matches"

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

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    def __repr__(self) -> str:
        return f"<Match id={self.id} title={self.title!r} status={self.status}>"
