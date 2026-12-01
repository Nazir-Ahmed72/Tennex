"""Live processing status over WebSocket: /ws/matches/{id} (FR7.1, FR7.3, FR17.16; SEC-1).

Protocol:
    1. The client connects and sends {"token": "<access token>"} as its first message.
       (Browsers cannot set an Authorization header on a WebSocket, and a token in the URL would
       be written to the server's access log.)
    2. The server checks the token and that the user may see the match (owner or admin), then
       sends WsMessage objects (contracts/messages.py):
         status  {"status", "progress", "stage", "message"}  whenever something changes
         error   {"message", "stage"}                        when processing failed
       and closes after the match is completed or failed.

The worker writes progress to the jobs table and the server polls it every second: no message
broker is needed (refinement 1).
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.api.deps import can_access_match
from app.contracts.messages import MessageType, WsMessage
from app.db.models import Job, JobRunner, JobStatus, Match, MatchStatus, User, UserStatus
from app.db.session import get_session_factory
from app.jobs import fail_stale_jobs, latest_job
from app.runners import colab
from app.security import TokenError, decode_access_token

logger = logging.getLogger(__name__)

router = APIRouter()

POLL_INTERVAL_S = 1.0
AUTH_TIMEOUT_S = 10.0
# Application close codes (4000-4999 are free for applications).
CLOSE_UNAUTHORIZED = 4401
CLOSE_NOT_FOUND = 4404
CLOSE_DONE = 1000
TERMINAL_STATUSES = (MatchStatus.COMPLETED.value, MatchStatus.FAILED.value)

STATUS_TEXT = {
    MatchStatus.REGISTERED.value: "Video received",
    MatchStatus.QUEUED.value: "Waiting in the processing queue",
    MatchStatus.PROCESSING.value: "Processing",
    MatchStatus.COMPLETED.value: "Processing finished",
    MatchStatus.FAILED.value: "Processing failed",
}


def _authorize(token: str, secret: str, match_id: int) -> bool:
    """Same rules as the HTTP endpoints: an active account that owns the match, or an admin."""
    try:
        user_id = decode_access_token(token, secret)
    except TokenError:
        return False
    with get_session_factory()() as db:
        user, match = db.get(User, user_id), db.get(Match, match_id)
        return (user is not None and user.status == UserStatus.ACTIVE.value
                and match is not None and can_access_match(user, match))


def snapshot(match_id: int) -> dict[str, Any] | None:
    """Current status of the match and its latest job; None if the match is gone."""
    with get_session_factory()() as db:
        job = latest_job(db, match_id)
        if job is not None and job.status == JobStatus.RUNNING.value:
            fail_stale_jobs(db)  # a dead worker shows as failed instead of hanging at its last stage
            db.refresh(job)
        match = db.get(Match, match_id)
        if match is None:
            return None
        return {
            "status": match.status,
            "progress": round(job.progress if job else match.progress, 4),
            "stage": job.stage if job else None,
            "message": match.error_message or _status_text(match, job),
        }


def _status_text(match: Match, job: Job | None) -> str:
    """The line shown on the status page; while processing it also says WHERE (Phase 4b)."""
    if match.status != MatchStatus.PROCESSING.value or job is None:
        return STATUS_TEXT.get(match.status, match.status)
    if job.runner == JobRunner.COLAB.value:
        return colab.STAGE_TEXT.get(job.stage, "Processing on Google Colab")
    return "Processing on this PC"


def _message(match_id: int, kind: MessageType, payload: dict[str, Any]) -> str:
    return WsMessage(type=kind, match_id=match_id, payload=payload).model_dump_json()


async def _receive_token(websocket: WebSocket) -> str | None:
    try:
        first = await asyncio.wait_for(websocket.receive_json(), timeout=AUTH_TIMEOUT_S)
    except (asyncio.TimeoutError, ValueError, KeyError):  # asyncio's own class on Python 3.10
        return None
    token = first.get("token") if isinstance(first, dict) else None
    return token if isinstance(token, str) else None


@router.websocket("/ws/matches/{match_id}")
async def match_status(websocket: WebSocket, match_id: int) -> None:
    try:
        await _serve(websocket, match_id)
    except WebSocketDisconnect:
        logger.debug("Status socket for match %s closed by the client", match_id)


async def _serve(websocket: WebSocket, match_id: int) -> None:
    await websocket.accept()
    settings = websocket.app.state.settings
    token = await _receive_token(websocket)
    if token is None or not await run_in_threadpool(_authorize, token, settings.jwt_secret, match_id):
        # Unknown match and someone else's match look the same (FR22.8).
        await websocket.close(code=CLOSE_UNAUTHORIZED if token is None else CLOSE_NOT_FOUND)
        return

    last: dict[str, Any] | None = None
    while True:
        current = await run_in_threadpool(snapshot, match_id)
        if current is None:
            await websocket.send_text(_message(match_id, MessageType.ERROR,
                                               {"message": "The match was deleted", "stage": None}))
            await websocket.close(code=CLOSE_NOT_FOUND)
            return
        if current != last:
            await websocket.send_text(_message(match_id, MessageType.STATUS, current))
            last = current
        if current["status"] in TERMINAL_STATUSES:
            if current["status"] == MatchStatus.FAILED.value:
                await websocket.send_text(_message(match_id, MessageType.ERROR,
                                                   {"message": current["message"], "stage": current["stage"]}))
            await websocket.close(code=CLOSE_DONE)
            return
        await asyncio.sleep(POLL_INTERVAL_S)
