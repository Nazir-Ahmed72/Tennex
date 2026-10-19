"""Match events (Module 6 output) and gatekeeper rejections.

Events are the single source of truth for everything downstream: the scoring
FSM (M5), commentary (M7), shots (M12), statistics (M13) and win probability (M14).
Corrections never edit an event: a new event with source="manual" and
`supersedes` set to the old event_id replaces it (Module 13 FE-6).
"""

from __future__ import annotations

import enum
from typing import Literal
from uuid import uuid4

from pydantic import Field, model_validator

from app.contracts.common import NonNegativeInt, PlayerId, Point2D, ServeNumber, StrictModel

EVENTS_SCHEMA_VERSION = 1


class EventType(str, enum.Enum):
    ACE = "ace"
    FAULT = "fault"
    DOUBLE_FAULT = "double_fault"
    NET_FAULT = "net_fault"
    LET = "let"
    WINNER = "winner"
    UNFORCED_ERROR = "unforced_error"
    IN_OUT_CALL = "in_out_call"


class EventSource(str, enum.Enum):
    DETECTOR = "detector"  # produced by the event engine
    MANUAL = "manual"  # entered by a user as a correction


# These event types always finish the point; FAULT and LET never do.
# NET_FAULT and IN_OUT_CALL can do either (e.g. a net fault on a first serve vs. in a rally).
POINT_ENDING_TYPES = {EventType.ACE, EventType.DOUBLE_FAULT, EventType.WINNER, EventType.UNFORCED_ERROR}
NON_ENDING_TYPES = {EventType.FAULT, EventType.LET}


class Event(StrictModel):
    schema_version: Literal[1] = EVENTS_SCHEMA_VERSION
    event_id: str = Field(default_factory=lambda: uuid4().hex, min_length=1)
    match_id: int = Field(gt=0)
    type: EventType
    frame_idx: NonNegativeInt
    t_ms: NonNegativeInt

    player_id: PlayerId | None = None  # who served or hit the shot
    serve_number: ServeNumber | None = None  # set for serve-related events
    call: Literal["in", "out"] | None = None  # required for in_out_call
    location_m: Point2D | None = None  # bounce position, court metres
    location_px: Point2D | None = None  # bounce position, pixels

    ends_point: bool = False
    point_winner: PlayerId | None = None

    confidence: float | None = Field(default=None, ge=0.0, le=1.0)
    source: EventSource = EventSource.DETECTOR
    supersedes: str | None = None
    # Measured values that explain the decision (distances, thresholds, ...), for auditing.
    details: dict[str, float | int | str | bool | None] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _check_consistency(self) -> Event:
        if self.ends_point != (self.point_winner is not None):
            raise ValueError("point_winner must be set exactly when ends_point is true")
        if self.type in POINT_ENDING_TYPES and not self.ends_point:
            raise ValueError(f"{self.type.value} always ends the point")
        if self.type in NON_ENDING_TYPES and self.ends_point:
            raise ValueError(f"{self.type.value} never ends the point")
        if self.type == EventType.IN_OUT_CALL and self.call is None:
            raise ValueError("in_out_call requires call ('in' or 'out')")
        if self.supersedes is not None and self.source != EventSource.MANUAL:
            raise ValueError("only manual events can supersede another event")
        return self


GateCheck = Literal["timing", "ball_continuity", "player_presence"]


class GateRejection(StrictModel):
    """A candidate event that the gatekeeper refused (Module 6 FE-10, FE-11)."""

    schema_version: Literal[1] = EVENTS_SCHEMA_VERSION
    match_id: int = Field(gt=0)
    candidate_type: EventType
    frame_idx: NonNegativeInt
    t_ms: NonNegativeInt
    failed_checks: list[GateCheck] = Field(min_length=1)
    # Measured value of every check, e.g. {"seconds_since_last": 1.2, "ball_visible_ratio": 0.35, ...}
    measurements: dict[str, float]
    thresholds: dict[str, float]
