"""Request and response bodies of the HTTP API.

These are API shapes, not data contracts (those live in app.contracts). Request bodies forbid
unknown fields like the contracts do, so a typo in a client is an error rather than ignored.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.contracts.game_state import GameState
from app.db.models import EMAIL_MAX_LEN, NAME_MAX_LEN, USERNAME_MAX_LEN, UserRole, UserStatus
from app.security import BCRYPT_MAX_PASSWORD_BYTES

MIN_PASSWORD_LEN = 8  # FR2.1
MIN_USERNAME_LEN = 3
USERNAME_PATTERN = r"^[A-Za-z0-9_.-]+$"
# Deliberately simple: one @, something on both sides, a dot in the domain. Email verification
# is not provided (LI-15), so a stricter check would only refuse unusual but valid addresses.
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")

# Account types a visitor may request; admin accounts are never self-requested (FR2.2, FR22.14).
SignUpRole = Literal["general", "coach", "broadcaster", "organizer"]


class RequestModel(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class RegisterRequest(RequestModel):
    """Sign-up form (FR2.1-FR2.4)."""

    full_name: str = Field(min_length=1, max_length=NAME_MAX_LEN)
    email: str = Field(max_length=EMAIL_MAX_LEN)
    username: str = Field(min_length=MIN_USERNAME_LEN, max_length=USERNAME_MAX_LEN, pattern=USERNAME_PATTERN)
    password: str
    password_confirm: str
    organisation: str | None = Field(default=None, max_length=NAME_MAX_LEN)
    role: SignUpRole

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        if not EMAIL_RE.match(value):
            raise ValueError("enter a valid email address")
        return value.lower()  # stored lower-case so uniqueness ignores case

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        return value.lower()

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        if len(value) < MIN_PASSWORD_LEN:
            raise ValueError(f"password must have at least {MIN_PASSWORD_LEN} characters")
        if not (re.search(r"[A-Za-z]", value) and re.search(r"\d", value)):
            raise ValueError("password must include letters and digits")
        if len(value.encode("utf-8")) > BCRYPT_MAX_PASSWORD_BYTES:
            raise ValueError(f"password must be at most {BCRYPT_MAX_PASSWORD_BYTES} bytes")
        return value

    @field_validator("organisation")
    @classmethod
    def _blank_organisation_is_none(cls, value: str | None) -> str | None:
        return value or None

    @model_validator(mode="after")
    def _passwords_match(self) -> RegisterRequest:
        if self.password != self.password_confirm:
            raise ValueError("password_confirm does not match password")
        return self


class LoginRequest(RequestModel):
    """FR1.1: sign in with a username or an email address."""

    login: str = Field(min_length=1, max_length=EMAIL_MAX_LEN)
    password: str = Field(min_length=1, max_length=256)


class UserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    email: str
    username: str
    full_name: str
    organisation: str | None
    role: UserRole
    status: UserStatus
    created_at: datetime


class AdminUserOut(UserOut):
    """What an administrator sees in the approvals list (FR14.1)."""

    approved_at: datetime | None
    rejected_at: datetime | None
    approved_by: int | None


class RegisterResponse(BaseModel):
    user: UserOut
    message: str


class TokenResponse(BaseModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_in: int  # seconds
    user: UserOut


class MatchOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    source_uri: str | None  # original file name of an upload
    status: str
    progress: float
    error_message: str | None
    visibility: str
    owner_id: int | None
    tournament_id: int | None
    round: str | None
    match_date: date | None
    player1_name: str | None
    player2_name: str | None
    surface: str | None
    best_of: int
    duration_s: float | None
    fps: float | None
    width: int | None
    height: int | None
    frame_count: int | None
    created_at: datetime
    updated_at: datetime


class PublicMatchOut(BaseModel):
    """What anyone may see of a published match (FR3, FR22.9): no owner, no error details."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    player1_name: str | None
    player2_name: str | None
    surface: str | None
    best_of: int
    match_date: date | None
    tournament_id: int | None
    round: str | None
    duration_s: float | None
    created_at: datetime


class GameStateOut(BaseModel):
    """A score state with the playback time it applies from, so the player can show the score
    at any position (t_ms of the event that produced it; 0 for the start state)."""

    t_ms: int
    state: GameState


class HealthOut(BaseModel):
    status: Literal["ok", "degraded"]
    database: bool


class MediaTokenOut(BaseModel):
    """CI-6: a token for this match's video URLs (?token=...), because <video> cannot send headers."""
    token: str
    expires_in: int  # seconds


class OverlayStatusOut(BaseModel):
    """Where the browser-playable overlay video of a match is (app/overlay.py)."""
    state: Literal["missing", "rendering", "ready", "failed"]
    message: str | None
    can_render: bool  # the match has the tracks a render needs
