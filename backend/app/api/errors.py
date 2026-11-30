"""One error shape for the whole API: {"detail": {"code": "...", "message": "..."}}.

The code lets the web client choose a screen (e.g. the Pending notice, FR1.3); the message is
shown as is. Request validation errors keep FastAPI's 422 format, which names every invalid
field (FR2.3, USE-3).
"""

from __future__ import annotations

from fastapi import HTTPException, status

# Texts fixed by the SRS.
MSG_BAD_CREDENTIALS = "Incorrect username or password"  # FR1.2, FR22.3: never says which part
MSG_NO_PERMISSION = "You don't have permission to view this page"  # FR22.11
MSG_MATCH_NOT_FOUND = "Match not found"  # FR22.8: a foreign match looks like a missing one


def api_error(status_code: int, code: str, message: str, **extra: str) -> HTTPException:
    headers = {"WWW-Authenticate": "Bearer"} if status_code == status.HTTP_401_UNAUTHORIZED else None
    return HTTPException(status_code, detail={"code": code, "message": message, **extra}, headers=headers)
