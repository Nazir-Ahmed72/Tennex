"""Convert between the JSON contracts (Event, GameState) and their database rows.

The worker, the Colab importer and the API all go through these functions, so a contract
stored in the database always comes back identical (the tests check the round trip).
Only pydantic contracts are imported here: safe for the web environment (no torch).
"""

from __future__ import annotations

from app.contracts.events import Event
from app.contracts.game_state import GameState
from app.db.models import EventRow, GameStateRow

# Event fields kept as real columns because the API filters or sorts on them;
# every other field goes into EventRow.data.
EVENT_COLUMNS = (
    "event_id",
    "match_id",
    "type",
    "frame_idx",
    "t_ms",
    "player_id",
    "ends_point",
    "point_winner",
    "source",
    "supersedes",
)


def event_to_row(event: Event) -> EventRow:
    dumped = event.model_dump(mode="json")
    columns = {name: dumped.pop(name) for name in EVENT_COLUMNS}
    return EventRow(**columns, data=dumped)


def row_to_event(row: EventRow) -> Event:
    """Rebuild and re-validate the contract, so a hand-edited row cannot pass silently."""
    fields = {name: getattr(row, name) for name in EVENT_COLUMNS}
    return Event.model_validate({**row.data, **fields})


def state_to_row(state: GameState, t_ms: int) -> GameStateRow:
    """GameState has no time of its own; t_ms is the time of the event that produced it
    (0 for the start state) so the player can show the score at any playback position."""
    return GameStateRow(
        match_id=state.match_id,
        after_event_id=state.after_event_id,
        t_ms=t_ms,
        state=state.model_dump(mode="json"),
    )


def row_to_state(row: GameStateRow) -> GameState:
    return GameState.model_validate(row.state)
