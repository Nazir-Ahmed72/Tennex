"""Password hashing and login tokens (SRS Module 9 FE-12; SEC-4, SEC-6).

Passwords are stored only as salted bcrypt hashes and never logged (SEC-4). A login returns a
signed JWT access token that the client sends as ``Authorization: Bearer <token>``. Tokens are
short-lived (JWT_EXPIRE_MINUTES, 30 by default); an active client renews its token through
/api/auth/refresh, so a session ends after that many minutes without activity (SEC-6, FR22.12).

Media tokens (CI-6): a browser <video> element cannot send an Authorization header, so the client
asks for a media token and puts it in the video URL (?token=...). A media token opens only the
video files of ONE match, cannot be used as a login token, and expires after MEDIA_TOKEN_MINUTES.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

JWT_ALGORITHM = "HS256"
MIN_JWT_SECRET_LEN = 32
BCRYPT_ROUNDS = 12
# bcrypt only uses the first 72 bytes of a password; longer ones are refused at sign-up
# instead of being silently truncated.
BCRYPT_MAX_PASSWORD_BYTES = 72
# A media token outlives the 30 min login token so a long video keeps playing (seeking sends new
# range requests); it only opens one match's video files.
MEDIA_TOKEN_MINUTES = 240
MEDIA_SCOPE = "media"

# Hash of a random password, checked when the account does not exist so that a sign-in for an
# unknown name takes as long as one with a wrong password (FR1.2: reveal nothing).
_DUMMY_HASH = bcrypt.hashpw(b"tennex-no-such-user", bcrypt.gensalt(BCRYPT_ROUNDS)).decode()


class TokenError(Exception):
    """The token is missing, malformed, expired or signed with another secret."""


def check_jwt_secret(secret: str) -> None:
    """Refuse to start the API with a missing or guessable secret: anyone holding it can sign tokens."""
    if len(secret) < MIN_JWT_SECRET_LEN:
        raise RuntimeError(
            f"JWT_SECRET must be set in .env and be at least {MIN_JWT_SECRET_LEN} characters long. "
            'Generate one with: .venv\\Scripts\\python -c "import secrets; print(secrets.token_urlsafe(48))"'
        )


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8"), bcrypt.gensalt(BCRYPT_ROUNDS)).decode("ascii")


def verify_password(password: str, password_hash: str | None) -> bool:
    """Constant-effort check; a None hash (unknown user) still runs bcrypt and returns False."""
    candidate = password.encode("utf-8")[:BCRYPT_MAX_PASSWORD_BYTES]
    if password_hash is None:
        bcrypt.checkpw(candidate, _DUMMY_HASH.encode("ascii"))
        return False
    try:
        return bcrypt.checkpw(candidate, password_hash.encode("ascii"))
    except ValueError:  # stored value is not a bcrypt hash
        return False


def create_access_token(user_id: int, role: str, secret: str, expire_minutes: int,
                        now: datetime | None = None) -> str:
    """The role is included for the client's navigation only; the server always re-reads it
    from the database, so a changed or deactivated account takes effect immediately."""
    issued = now or datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": issued,
        "exp": issued + timedelta(minutes=expire_minutes),
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def _decode(token: str, secret: str) -> dict:
    try:
        return jwt.decode(token, secret, algorithms=[JWT_ALGORITHM], options={"require": ["sub", "exp"]})
    except jwt.PyJWTError as exc:
        raise TokenError(str(exc)) from exc


def _user_id(payload: dict) -> int:
    try:
        return int(payload["sub"])
    except (TypeError, ValueError) as exc:
        raise TokenError("bad subject") from exc


def decode_access_token(token: str, secret: str) -> int:
    """Return the user id in a valid login token. Media tokens are refused here."""
    payload = _decode(token, secret)
    if payload.get("scope") is not None:
        raise TokenError("not a login token")
    return _user_id(payload)


def create_media_token(user_id: int, match_id: int, secret: str, expire_minutes: int = MEDIA_TOKEN_MINUTES,
                       now: datetime | None = None) -> str:
    issued = now or datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "scope": MEDIA_SCOPE,
        "mid": match_id,
        "iat": issued,
        "exp": issued + timedelta(minutes=expire_minutes),
    }
    return jwt.encode(payload, secret, algorithm=JWT_ALGORITHM)


def decode_media_token(token: str, secret: str, match_id: int) -> int:
    """Return the user id in a valid media token for this match."""
    payload = _decode(token, secret)
    if payload.get("scope") != MEDIA_SCOPE or payload.get("mid") != match_id:
        raise TokenError("not a media token for this match")
    return _user_id(payload)
