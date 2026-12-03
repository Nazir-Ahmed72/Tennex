"""Administrator screens (SEC-2: administrators only).

Users & Approvals (SRS M14; FR14.1-FR14.5, FR22.6): approve or reject sign-ups; change an account's
type, deactivate, reactivate and reset its password. An administrator cannot change their own
type or deactivate themselves, and the last active administrator cannot lose that role, so the
system is never left without one.

Publish Public Matches (SRS M15; FR15.1-FR15.5): an administrator's own completed uploads can be
published to the public area and unpublished again. Only administrator uploads can become public.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Query, status
from sqlalchemy import func, or_, select

from app.api.deps import AdminUser, AppSettings, DbSession
from app.api.errors import api_error
from app.api.match_views import search, to_match_out
from app.api.schemas import (
    AdminUserOut,
    PasswordResetRequest,
    PublishableMatchOut,
    RoleChangeRequest,
)
from app.db.models import Match, MatchStatus, User, UserRole, UserStatus, Visibility
from app.overlay import OverlayState, can_render, overlay_status, start_render
from app.security import hash_password

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin", tags=["admin"])


@router.get("/users", response_model=list[AdminUserOut])
def list_users(
    _admin: AdminUser,
    db: DbSession,
    status_filter: Annotated[UserStatus | None, Query(alias="status")] = None,
    role: UserRole | None = None,
    q: Annotated[str | None, Query(max_length=100, description="matches name, username or email")] = None,
) -> list[User]:
    """FR14.1, FR14.5: filters combine; oldest requests first so none waits forever."""
    stmt = select(User).order_by(User.created_at, User.id)
    if status_filter is not None:
        stmt = stmt.where(User.status == status_filter.value)
    if role is not None:
        stmt = stmt.where(User.role == role.value)
    if q:
        pattern = f"%{q.strip().lower()}%"
        stmt = stmt.where(
            or_(User.full_name.ilike(pattern), User.username.ilike(pattern), User.email.ilike(pattern))
        )
    return list(db.scalars(stmt))


def _pending_user(db: DbSession, user_id: int) -> User:
    """FR22.6: only a Pending request can be decided."""
    user = db.get(User, user_id)
    if user is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "user_not_found", "User not found")
    if user.status != UserStatus.PENDING.value:
        raise api_error(status.HTTP_409_CONFLICT, "not_pending", f"This account is already {user.status}")
    return user


@router.post("/users/{user_id}/approve", response_model=AdminUserOut)
def approve_user(user_id: int, admin: AdminUser, db: DbSession) -> User:
    """FR14.2: the account becomes Active and can sign in."""
    user = _pending_user(db, user_id)
    user.status = UserStatus.ACTIVE.value
    user.approved_at = datetime.now(timezone.utc)
    user.approved_by = admin.id
    db.commit()
    logger.info("Admin %s approved user %s", admin.id, user.id)
    return user


@router.post("/users/{user_id}/reject", response_model=AdminUserOut)
def reject_user(user_id: int, admin: AdminUser, db: DbSession) -> User:
    """FR14.3: the account becomes Rejected and cannot sign in. approved_by records who decided."""
    user = _pending_user(db, user_id)
    user.status = UserStatus.REJECTED.value
    user.rejected_at = datetime.now(timezone.utc)
    user.approved_by = admin.id
    db.commit()
    logger.info("Admin %s rejected user %s", admin.id, user.id)
    return user


# ---------------------------------------------------------------- account management (FR14.4)


def _user_or_404(db: DbSession, user_id: int) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "user_not_found", "User not found")
    return user


def _not_self(admin: User, user: User, what: str) -> None:
    if admin.id == user.id:
        raise api_error(status.HTTP_409_CONFLICT, "own_account", f"You cannot {what} your own account")


def _keeps_an_admin(db: DbSession, user: User) -> None:
    """Refuse a change that would leave no active administrator."""
    if user.role != UserRole.ADMIN.value or user.status != UserStatus.ACTIVE.value:
        return
    active_admins = db.scalar(select(func.count()).select_from(User).where(
        User.role == UserRole.ADMIN.value, User.status == UserStatus.ACTIVE.value))
    if (active_admins or 0) <= 1:
        raise api_error(status.HTTP_409_CONFLICT, "last_admin", "There must always be one active administrator")


@router.post("/users/{user_id}/role", response_model=AdminUserOut)
def change_role(user_id: int, body: RoleChangeRequest, admin: AdminUser, db: DbSession) -> User:
    """FR14.4: change the account type (FR22.14: further administrators are made this way)."""
    user = _user_or_404(db, user_id)
    _not_self(admin, user, "change the type of")
    if body.role.value != UserRole.ADMIN.value:
        _keeps_an_admin(db, user)
    user.role = body.role.value
    db.commit()
    logger.info("Admin %s changed the type of user %s to %s", admin.id, user.id, user.role)
    return user


@router.post("/users/{user_id}/deactivate", response_model=AdminUserOut)
def deactivate_user(user_id: int, admin: AdminUser, db: DbSession) -> User:
    """FR14.4: a Deactivated user cannot sign in; their matches are kept and stay private."""
    user = _user_or_404(db, user_id)
    _not_self(admin, user, "deactivate")
    if user.status != UserStatus.ACTIVE.value:
        raise api_error(status.HTTP_409_CONFLICT, "not_active",
                        f"Only active accounts can be deactivated; this one is {user.status}")
    _keeps_an_admin(db, user)
    user.status = UserStatus.DEACTIVATED.value
    db.commit()
    logger.info("Admin %s deactivated user %s", admin.id, user.id)
    return user


@router.post("/users/{user_id}/reactivate", response_model=AdminUserOut)
def reactivate_user(user_id: int, admin: AdminUser, db: DbSession) -> User:
    user = _user_or_404(db, user_id)
    if user.status != UserStatus.DEACTIVATED.value:
        raise api_error(status.HTTP_409_CONFLICT, "not_deactivated", f"This account is {user.status}, not deactivated")
    user.status = UserStatus.ACTIVE.value
    user.failed_login_count, user.locked_until = 0, None
    db.commit()
    logger.info("Admin %s reactivated user %s", admin.id, user.id)
    return user


@router.post("/users/{user_id}/reset_password", response_model=AdminUserOut)
def reset_password(user_id: int, body: PasswordResetRequest, admin: AdminUser, db: DbSession) -> User:
    """FR14.4, LI-15: passwords are reset only by an administrator. Also lifts a sign-in lockout."""
    user = _user_or_404(db, user_id)
    user.password_hash = hash_password(body.password)
    user.failed_login_count, user.locked_until = 0, None
    db.commit()
    logger.info("Admin %s reset the password of user %s", admin.id, user.id)  # never the password (SEC-4)
    return user


# ---------------------------------------------------------------- publishing (FR15)


def _publish_state(match: Match) -> str:
    if match.visibility == Visibility.PUBLIC.value:
        return "published"
    if match.status == MatchStatus.COMPLETED.value:
        return "ready"
    return "failed" if match.status == MatchStatus.FAILED.value else "processing"


@router.get("/publishable", response_model=list[PublishableMatchOut])
def list_publishable(
    _admin: AdminUser, db: DbSession, q: str | None = None,
    state: Annotated[str | None, Query(pattern="^(processing|ready|published|failed)$")] = None,
) -> list[PublishableMatchOut]:
    """FR15.2, FR15.5: matches uploaded by administrators, newest first, with their publish state."""
    admin_ids = select(User.id).where(User.role == UserRole.ADMIN.value)
    stmt = search(select(Match).where(Match.owner_id.in_(admin_ids)), q)
    matches = list(db.scalars(stmt.order_by(Match.created_at.desc(), Match.id.desc())))
    out = [PublishableMatchOut(**m_out.model_dump(), publish_state=_publish_state(m))
           for m, m_out in zip(matches, to_match_out(db, matches, with_owner=True), strict=True)]
    return [m for m in out if state is None or m.publish_state == state]


def _admin_upload(db: DbSession, match_id: int) -> Match:
    match = db.get(Match, match_id)
    if match is None:
        raise api_error(status.HTTP_404_NOT_FOUND, "match_not_found", "Match not found")
    owner = db.get(User, match.owner_id) if match.owner_id is not None else None
    if owner is None or owner.role != UserRole.ADMIN.value:
        raise api_error(status.HTTP_409_CONFLICT, "not_admin_upload",
                        "Only matches uploaded by an administrator can be made public")
    return match


def _publishable_out(db: DbSession, match: Match) -> PublishableMatchOut:
    m_out = to_match_out(db, [match], with_owner=True)[0]
    return PublishableMatchOut(**m_out.model_dump(), publish_state=_publish_state(match))


@router.post("/matches/{match_id}/publish", response_model=PublishableMatchOut)
def publish_match(match_id: int, admin: AdminUser, db: DbSession, settings: AppSettings) -> PublishableMatchOut:
    """FR15.3: only a completed administrator upload can be published. Its overlay video is
    started if it does not exist yet, so viewers can watch it."""
    match = _admin_upload(db, match_id)
    if match.status != MatchStatus.COMPLETED.value:
        raise api_error(status.HTTP_409_CONFLICT, "not_completed", "Only completed matches can be published")
    match.visibility = Visibility.PUBLIC.value
    match.published_at = datetime.now(timezone.utc)
    db.commit()
    state, _ = overlay_status(settings, match.id)
    if state in (OverlayState.MISSING, OverlayState.FAILED) and can_render(settings, match.id):
        try:
            start_render(settings, match.id)
        except OSError:
            logger.exception("Match %s published, but its overlay render could not be started", match.id)
    logger.info("Admin %s published match %s", admin.id, match.id)
    return _publishable_out(db, match)


@router.post("/matches/{match_id}/unpublish", response_model=PublishableMatchOut)
def unpublish_match(match_id: int, admin: AdminUser, db: DbSession) -> PublishableMatchOut:
    """FR15.4: removed from the public area at once; the match and its outputs are kept."""
    match = _admin_upload(db, match_id)
    match.visibility = Visibility.PRIVATE.value
    match.published_at = None
    db.commit()
    logger.info("Admin %s unpublished match %s", admin.id, match.id)
    return _publishable_out(db, match)
