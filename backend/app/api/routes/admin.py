"""Account approvals for administrators (SRS Module 9 FE-17; FR14.1-FR14.3, FR14.5, FR22.6; SEC-2)."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Annotated

from fastapi import APIRouter, Query, status
from sqlalchemy import or_, select

from app.api.deps import AdminUser, DbSession
from app.api.errors import api_error
from app.api.schemas import AdminUserOut
from app.db.models import User, UserRole, UserStatus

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
