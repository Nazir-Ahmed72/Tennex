"""Shared FastAPI dependencies: settings, the signed-in user, role checks and match ownership.

Every match endpoint gets its match through get_owned_match, so the ownership rule (SEC-1,
FR22.7, FR22.8) lives in one place and is covered by one set of tests.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timezone
from typing import Annotated

from fastapi import Depends, Query, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.api.errors import MSG_MATCH_NOT_FOUND, MSG_NO_PERMISSION, api_error
from app.config import Settings
from app.db.models import Match, User, UserRole, UserStatus
from app.db.session import get_db
from app.security import TokenError, decode_access_token, decode_media_token

# auto_error=False: we return our own error shape instead of FastAPI's bare 403.
_bearer = HTTPBearer(auto_error=False)


def as_utc(value: datetime | None) -> datetime | None:
    """SQLite returns naive datetimes even for timezone-aware columns; PostgreSQL does not.
    Treat naive values as UTC so comparisons work the same on both."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=timezone.utc)


def get_app_settings(request: Request) -> Settings:
    """The settings the app was created with (tests pass their own)."""
    return request.app.state.settings


DbSession = Annotated[Session, Depends(get_db)]
AppSettings = Annotated[Settings, Depends(get_app_settings)]


def get_current_user(
    db: DbSession,
    settings: AppSettings,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> User:
    """The account behind the Bearer token. The account is re-read on every request, so a
    deactivated user loses access at once even with an unexpired token (SEC-3)."""
    if credentials is None:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "not_authenticated", "Sign in to continue")
    try:
        user_id = decode_access_token(credentials.credentials, settings.jwt_secret)
    except TokenError:
        raise api_error(
            status.HTTP_401_UNAUTHORIZED, "session_expired", "Your session has ended. Sign in again"
        ) from None
    user = db.get(User, user_id)
    if user is None or user.status != UserStatus.ACTIVE.value:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "account_inactive", "This account is not active")
    return user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require_role(*roles: UserRole) -> Callable[[User], User]:
    """Dependency factory: only the listed roles pass (SEC-2, FR22.11). List ADMIN explicitly
    where administrators should also pass; nothing is implied."""
    allowed = {role.value for role in roles}

    def _check(user: CurrentUser) -> User:
        if user.role not in allowed:
            raise api_error(status.HTTP_403_FORBIDDEN, "forbidden", MSG_NO_PERMISSION)
        return user

    return _check


AdminUser = Annotated[User, Depends(require_role(UserRole.ADMIN))]


def can_access_match(user: User, match: Match) -> bool:
    """SEC-1: only the owner or an administrator may see a match, its video or its outputs."""
    return user.role == UserRole.ADMIN.value or match.owner_id == user.id


def get_owned_match(match_id: int, user: CurrentUser, db: DbSession) -> Match:
    """The match in the path, if the user may access it. Someone else's match gives the same
    404 as a missing one, so match ids reveal nothing (FR22.8)."""
    match = db.get(Match, match_id)
    if match is None or not can_access_match(user, match):
        raise api_error(status.HTTP_404_NOT_FOUND, "match_not_found", MSG_MATCH_NOT_FOUND)
    return match


OwnedMatch = Annotated[Match, Depends(get_owned_match)]


def get_media_match(
    match_id: int,
    db: DbSession,
    settings: AppSettings,
    credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
    token: Annotated[str | None, Query(description="media token from POST .../media_token")] = None,
) -> Match:
    """For the video files only (CI-6): a login token in the header, or a media token for this
    match in the URL, because a browser <video> element cannot send headers. Same ownership
    rule and the same 404 as get_owned_match."""
    try:
        if credentials is not None:
            user_id = decode_access_token(credentials.credentials, settings.jwt_secret)
        elif token is not None:
            user_id = decode_media_token(token, settings.jwt_secret, match_id)
        else:
            raise api_error(status.HTTP_401_UNAUTHORIZED, "not_authenticated", "Sign in to continue")
    except TokenError:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "session_expired",
                        "Your session has ended. Sign in again") from None
    user = db.get(User, user_id)
    if user is None or user.status != UserStatus.ACTIVE.value:
        raise api_error(status.HTTP_401_UNAUTHORIZED, "account_inactive", "This account is not active")
    return get_owned_match(match_id, user, db)


MediaMatch = Annotated[Match, Depends(get_media_match)]
