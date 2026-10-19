"""WebSocket message envelope.

Every message pushed to the browser on /ws/matches/{match_id} has this shape:
    {"type": "...", "match_id": 7, "ts": "2026-10-12T10:00:00Z", "payload": {...}}

Payload by type:
    status      {"status": "processing", "progress": 0.42, "stage": "ball", "message": "..."}
    progress    {"stage": "ball", "progress": 0.42}
    event       an Event (contracts/events.py)
    score       a GameState (contracts/game_state.py)
    commentary  defined in Module 7
    error       {"message": "...", "stage": "ball" | null}
"""

from __future__ import annotations

import enum
from datetime import datetime
from typing import Any, Literal

from pydantic import Field

from app.contracts.common import StrictModel, utcnow

MESSAGES_SCHEMA_VERSION = 1


class MessageType(str, enum.Enum):
    STATUS = "status"
    PROGRESS = "progress"
    EVENT = "event"
    SCORE = "score"
    COMMENTARY = "commentary"
    ERROR = "error"


class WsMessage(StrictModel):
    schema_version: Literal[1] = MESSAGES_SCHEMA_VERSION
    type: MessageType
    match_id: int = Field(gt=0)
    ts: datetime = Field(default_factory=utcnow)
    payload: dict[str, Any] = Field(default_factory=dict)
