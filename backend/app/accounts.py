"""Account operations shared by the API and the command line."""

from __future__ import annotations

from datetime import datetime, timezone

from pydantic import ValidationError
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.api.schemas import RegisterRequest
from app.db.models import User, UserRole, UserStatus
from app.security import hash_password


class AccountError(ValueError):
    """A readable reason why the account was not created."""


def create_first_admin(db: Session, email: str, username: str, full_name: str, password: str) -> User:
    """FR22.14: the first administrator is created from the command line, already Active.

    Further administrators are created by an existing administrator, so this refuses when one
    exists. The same field rules as sign-up apply (FR2.1).
    """
    if db.scalar(select(User.id).where(User.role == UserRole.ADMIN.value)) is not None:
        raise AccountError("An administrator already exists; further administrators are created in the app")
    try:
        form = RegisterRequest(
            full_name=full_name, email=email, username=username,
            password=password, password_confirm=password, role="general",
        )
    except ValidationError as exc:
        reasons = "; ".join(f"{'.'.join(map(str, e['loc'])) or 'form'}: {e['msg']}" for e in exc.errors())
        raise AccountError(reasons) from None
    taken = db.scalar(select(User.id).where(or_(User.email == form.email, User.username == form.username)))
    if taken is not None:
        raise AccountError("This email or username is already registered")

    now = datetime.now(timezone.utc)
    admin = User(
        email=form.email,
        username=form.username,
        password_hash=hash_password(form.password),
        full_name=form.full_name,
        role=UserRole.ADMIN.value,
        status=UserStatus.ACTIVE.value,
        approved_at=now,
    )
    db.add(admin)
    db.commit()
    return admin
