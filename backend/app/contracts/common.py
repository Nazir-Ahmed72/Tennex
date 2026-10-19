"""Small types shared by several contracts."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

# Player 1 is the player on the near half (y < 0) when the match starts.
# The ids then stay with the person, also after the players change ends.
PlayerId = Literal[1, 2]
ServeNumber = Literal[1, 2]
NonNegativeInt = Annotated[int, Field(ge=0)]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class StrictModel(BaseModel):
    """Base for all contract models: unknown fields are an error, not silently dropped."""

    model_config = ConfigDict(extra="forbid")


class Point2D(StrictModel):
    x: float
    y: float
