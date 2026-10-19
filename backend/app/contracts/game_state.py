"""Scoring state published by the FSM (Module 5 FE-8) after every point."""

from __future__ import annotations

import enum
from typing import Literal

from pydantic import Field, model_validator

from app.contracts.common import NonNegativeInt, PlayerId, ServeNumber, StrictModel

GAME_STATE_SCHEMA_VERSION = 1


class MatchPhase(str, enum.Enum):
    NOT_STARTED = "not_started"
    IN_PROGRESS = "in_progress"
    TIEBREAK = "tiebreak"
    FINISHED = "finished"


class GameState(StrictModel):
    schema_version: Literal[1] = GAME_STATE_SCHEMA_VERSION
    match_id: int = Field(gt=0)
    after_event_id: str | None = None  # the event that produced this state (None at match start)

    # All pairs are (player 1, player 2).
    points: tuple[NonNegativeInt, NonNegativeInt]  # raw points in the current game or tiebreak
    point_display: tuple[str, str]  # "0", "15", "30", "40", "AD", or tiebreak numbers
    games: tuple[NonNegativeInt, NonNegativeInt]  # games in the current set
    sets_won: tuple[NonNegativeInt, NonNegativeInt]
    completed_sets: list[tuple[NonNegativeInt, NonNegativeInt]] = Field(default_factory=list)

    server: PlayerId
    serve_number: ServeNumber
    serve_side: Literal["deuce", "ad"]
    phase: MatchPhase
    best_of: Literal[3, 5] = 3
    winner: PlayerId | None = None

    @model_validator(mode="after")
    def _check_consistency(self) -> GameState:
        if (self.phase == MatchPhase.FINISHED) != (self.winner is not None):
            raise ValueError("winner must be set exactly when phase is finished")
        if len(self.completed_sets) != sum(self.sets_won):
            raise ValueError("completed_sets must have one entry per set won")
        return self
