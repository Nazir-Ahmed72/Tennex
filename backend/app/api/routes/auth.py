"""Sign-up, sign-in and the current account (SRS Module 9 FE-11, FE-12; FR1, FR2, FR22.1-FR22.5;
SEC-3, SEC-4, SEC-5, SEC-6)."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, status
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import AppSettings, CurrentUser, DbSession, as_utc
from app.api.errors import MSG_BAD_CREDENTIALS, api_error
from app.api.schemas import LoginRequest, RegisterRequest, RegisterResponse, TokenResponse, UserOut
from app.config import Settings
from app.db.models import User, UserStatus
from app.security import create_access_token, hash_password, verify_password

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/auth", tags=["auth"])

# SEC-5, FR22.4: the 5th consecutive wrong password locks the account for 15 minutes.
MAX_FAILED_LOGINS = 5
LOCKOUT_MINUTES = 15

MSG_REGISTERED = "Your account request was sent. An administrator will review it before you can sign in."
# FR1.3: Pending is told it awaits approval; Rejected and Deactivated are told the account is not active.
INACTIVE_MESSAGES = {
    UserStatus.PENDING.value: ("account_pending", "Your account is awaiting administrator approval"),
    UserStatus.REJECTED.value: ("account_rejected", "Your registration was not approved. This account is not active"),
    UserStatus.DEACTIVATED.value: ("account_deactivated", "This account has been deactivated and is not active"),
}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _token_response(user: User, settings: Settings) -> TokenResponse:
    token = create_access_token(user.id, user.role, settings.jwt_secret, settings.jwt_expire_minutes)
    return TokenResponse(
        access_token=token, expires_in=settings.jwt_expire_minutes * 60, user=UserOut.model_validate(user)
    )


def _lock_message(locked_until: datetime) -> str:
    minutes = max(1, int((locked_until - _now()).total_seconds() // 60) + 1)
    return f"Too many failed sign-in attempts. Try again in {minutes} minute(s)"


@router.post("/register", response_model=RegisterResponse, status_code=status.HTTP_201_CREATED)
def register(body: RegisterRequest, db: DbSession) -> RegisterResponse:
    """FR2.4, FR22.1: create the account as Pending; it cannot sign in until approved."""
    for field in ("email", "username"):
        value = getattr(body, field)
        if db.scalar(select(User.id).where(getattr(User, field) == value)) is not None:
            raise api_error(status.HTTP_409_CONFLICT, "duplicate", f"This {field} is already registered", field=field)

    user = User(
        email=body.email,
        username=body.username,
        password_hash=hash_password(body.password),
        full_name=body.full_name,
        organisation=body.organisation,
        role=body.role,
        status=UserStatus.PENDING.value,
    )
    db.add(user)
    try:
        db.commit()
    except IntegrityError:  # a parallel sign-up took the email or username in between
        db.rollback()
        raise api_error(status.HTTP_409_CONFLICT, "duplicate", "This email or username is already registered") from None
    logger.info("Account requested: user %s (%s)", user.id, user.role)
    return RegisterResponse(user=UserOut.model_validate(user), message=MSG_REGISTERED)


def _find_account(db: DbSession, login: str) -> User | None:
    name = login.strip().lower()
    return db.scalar(select(User).where(or_(func.lower(User.email) == name, func.lower(User.username) == name)))


def _record_failure(db: DbSession, user: User) -> None:
    """FR22.3, FR22.4: count the failure; the 5th in a row locks the account."""
    user.failed_login_count += 1
    if user.failed_login_count >= MAX_FAILED_LOGINS:
        user.locked_until = _now() + timedelta(minutes=LOCKOUT_MINUTES)
        user.failed_login_count = 0
        logger.warning("Account %s locked after %d failed sign-ins", user.id, MAX_FAILED_LOGINS)
    db.commit()


@router.post("/login", response_model=TokenResponse)
def login(body: LoginRequest, db: DbSession, settings: AppSettings) -> TokenResponse:
    """FR1.1-FR1.3, FR22.2-FR22.5.

    The account status is only revealed after a correct password, so a guess at someone's
    username learns nothing beyond the generic error.
    """
    user = _find_account(db, body.login)
    if user is None:
        verify_password(body.password, None)  # same work as a real check
        raise api_error(status.HTTP_401_UNAUTHORIZED, "bad_credentials", MSG_BAD_CREDENTIALS)

    locked_until = as_utc(user.locked_until)
    if locked_until is not None and locked_until > _now():
        raise api_error(status.HTTP_403_FORBIDDEN, "account_locked", _lock_message(locked_until))

    if not verify_password(body.password, user.password_hash):
        _record_failure(db, user)
        if user.locked_until is not None and as_utc(user.locked_until) > _now():
            raise api_error(status.HTTP_403_FORBIDDEN, "account_locked", _lock_message(as_utc(user.locked_until)))
        raise api_error(status.HTTP_401_UNAUTHORIZED, "bad_credentials", MSG_BAD_CREDENTIALS)

    user.failed_login_count = 0
    user.locked_until = None
    db.commit()

    if user.status != UserStatus.ACTIVE.value:  # SEC-3, FR22.5
        code, message = INACTIVE_MESSAGES.get(user.status, ("account_inactive", "This account is not active"))
        raise api_error(status.HTTP_403_FORBIDDEN, code, message)

    logger.info("User %s signed in", user.id)
    return _token_response(user, settings)


@router.get("/me", response_model=UserOut)
def me(user: CurrentUser) -> User:
    return user


@router.post("/refresh", response_model=TokenResponse)
def refresh(user: CurrentUser, settings: AppSettings) -> TokenResponse:
    """SEC-6, FR22.12: the client calls this while the user is active; with no activity the
    token simply expires after JWT_EXPIRE_MINUTES and the session is over."""
    return _token_response(user, settings)
