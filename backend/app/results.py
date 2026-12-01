"""Load a processed match's results (events.jsonl, game_states.jsonl) into the database.

Used by the worker after processing and by scripts/import_tracks.py for Colab runs. The JSONL
files stay the record on disk; the tables are what the API serves. Loading replaces the match's
previous rows, so running it twice gives the same result. Contracts only: no model libraries.
"""

from __future__ import annotations

import json
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.orm import Session

from app.contracts.events import Event
from app.contracts.game_state import GameState
from app.contracts.manifest import RunManifest
from app.db.models import EventRow, GameStateRow, Match
from app.db.records import event_to_row, state_to_row
from app.storage import EVENTS_NAME, GAME_STATES_NAME, result_path

START_STATE_T_MS = 0  # the score before the first event applies from the start of the video


def read_jsonl(path: Path, model: type) -> list:
    """Every line validated against its contract; a broken line names the file and line."""
    rows = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                rows.append(model.model_validate(json.loads(line)))
            except ValueError as exc:
                raise ValueError(f"{path.name} line {n}: {exc}") from exc
    return rows


def read_results(data_dir: Path, match_id: int) -> tuple[list[Event], list[GameState]]:
    events_file = result_path(data_dir, match_id, EVENTS_NAME)
    states_file = result_path(data_dir, match_id, GAME_STATES_NAME)
    for path in (events_file, states_file):
        if not path.exists():
            raise FileNotFoundError(f"{path} is missing; the events stage has not run")
    return read_jsonl(events_file, Event), read_jsonl(states_file, GameState)


def state_times(events: list[Event], states: list[GameState]) -> list[int]:
    """t_ms for each state: the time of the event that produced it (0 for the start state)."""
    t_by_event = {e.event_id: e.t_ms for e in events}
    times = []
    for state in states:
        if state.after_event_id is None:
            times.append(START_STATE_T_MS)
        elif state.after_event_id in t_by_event:
            times.append(t_by_event[state.after_event_id])
        else:
            raise ValueError(f"game state refers to unknown event {state.after_event_id}")
    return times


def load_results(db: Session, data_dir: Path, match_id: int) -> tuple[int, int]:
    """Replace the match's events and game states with the files' contents. The caller commits.
    Returns (events, states) loaded."""
    events, states = read_results(data_dir, match_id)
    for item in (*events, *states):
        if item.match_id != match_id:
            raise ValueError(f"results belong to match {item.match_id}, not {match_id}")
    times = state_times(events, states)
    db.execute(delete(EventRow).where(EventRow.match_id == match_id))
    db.execute(delete(GameStateRow).where(GameStateRow.match_id == match_id))
    db.add_all(event_to_row(e) for e in events)
    db.flush()  # events first, so the state rows are inserted in file order after them
    db.add_all(state_to_row(s, t) for s, t in zip(states, times, strict=True))
    return len(events), len(states)


def apply_video_info(match: Match, manifest: RunManifest) -> None:
    """Module 1's exact metadata replaces the upload's header estimate (FR6.6)."""
    video = manifest.video
    match.fps, match.width, match.height, match.frame_count = video.fps, video.width, video.height, video.frame_count
    match.duration_s = round(video.frame_count / video.fps, 3)
