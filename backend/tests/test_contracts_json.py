"""JSON contracts: events, gatekeeper rejections, game state, WebSocket messages, manifest."""

from pathlib import Path

import pytest
from pydantic import ValidationError

from app.contracts.events import Event, EventSource, EventType, GateRejection
from app.contracts.export import build_contract_files
from app.contracts.game_state import GameState, MatchPhase
from app.contracts.manifest import (
    RunManifest,
    StageManifest,
    StageName,
    VideoInfo,
    chunk_count,
    chunk_frame_range,
    load_manifest,
    save_manifest,
)
from app.contracts.messages import MessageType, WsMessage

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------- Event ----------

def ace(**overrides) -> dict:
    base = {
        "match_id": 1, "type": "ace", "frame_idx": 300, "t_ms": 10000,
        "player_id": 1, "serve_number": 1, "location_m": {"x": 1.0, "y": 5.0},
        "ends_point": True, "point_winner": 1,
    }
    return {**base, **overrides}


def test_valid_event_round_trip():
    e = Event.model_validate(ace())
    assert e.type is EventType.ACE and len(e.event_id) == 32
    again = Event.model_validate_json(e.model_dump_json())
    assert again == e


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"point_winner": None}, "point_winner must be set"),
        ({"ends_point": False, "point_winner": None}, "always ends the point"),
        ({"type": "fault"}, "never ends the point"),
        ({"type": "in_out_call"}, "requires call"),
        ({"supersedes": "abc"}, "only manual events"),
        ({"player_id": 3}, "player_id"),
        ({"frame_idx": -1}, "frame_idx"),
        ({"confidence": 1.5}, "confidence"),
        ({"speed_kmh": 200}, "Extra inputs are not permitted"),
        ({"type": "smash"}, "type"),
    ],
)
def test_invalid_events_rejected(overrides, message):
    with pytest.raises(ValidationError, match=message):
        Event.model_validate(ace(**overrides))


def test_net_fault_and_in_out_call_may_or_may_not_end_point():
    Event.model_validate(ace(type="net_fault", ends_point=False, point_winner=None))
    Event.model_validate(ace(type="net_fault"))
    Event.model_validate(ace(type="in_out_call", call="out", ends_point=True, point_winner=2))


def test_manual_correction_supersedes():
    old = Event.model_validate(ace())
    fix = Event.model_validate(ace(type="winner", source="manual", supersedes=old.event_id))
    assert fix.source is EventSource.MANUAL and fix.supersedes == old.event_id


def test_gate_rejection():
    r = GateRejection(
        match_id=1, candidate_type=EventType.WINNER, frame_idx=10, t_ms=333,
        failed_checks=["ball_continuity"],
        measurements={"seconds_since_last": 5.0, "ball_visible_ratio": 0.2, "players_present_ratio": 0.9},
        thresholds={"min_seconds": 2.0, "min_ball_ratio": 0.4, "min_player_ratio": 0.5},
    )
    assert r.failed_checks == ["ball_continuity"]
    with pytest.raises(ValidationError):
        GateRejection.model_validate({**r.model_dump(), "failed_checks": []})
    with pytest.raises(ValidationError):
        GateRejection.model_validate({**r.model_dump(), "failed_checks": ["weather"]})


# ---------- GameState ----------

def state(**overrides) -> dict:
    base = {
        "match_id": 1, "points": (2, 1), "point_display": ("30", "15"), "games": (3, 2),
        "sets_won": (1, 0), "completed_sets": [(6, 4)], "server": 2, "serve_number": 1,
        "serve_side": "ad", "phase": "in_progress",
    }
    return {**base, **overrides}


def test_valid_game_state():
    s = GameState.model_validate(state())
    assert s.phase is MatchPhase.IN_PROGRESS and s.best_of == 3
    assert GameState.model_validate_json(s.model_dump_json()) == s


@pytest.mark.parametrize(
    "overrides,message",
    [
        ({"phase": "finished"}, "winner must be set"),
        ({"winner": 1}, "winner must be set"),
        ({"completed_sets": []}, "one entry per set"),
        ({"serve_side": "left"}, "serve_side"),
        ({"best_of": 4}, "best_of"),
        ({"points": (-1, 0)}, "points"),
    ],
)
def test_invalid_game_state(overrides, message):
    with pytest.raises(ValidationError, match=message):
        GameState.model_validate(state(**overrides))


def test_finished_match():
    GameState.model_validate(
        state(phase="finished", winner=1, sets_won=(2, 0), completed_sets=[(6, 4), (7, 6)])
    )


# ---------- WsMessage ----------

def test_ws_message():
    m = WsMessage(type=MessageType.STATUS, match_id=4, payload={"status": "processing", "progress": 0.5})
    data = m.model_dump(mode="json")
    assert data["type"] == "status" and data["ts"].endswith("Z")
    with pytest.raises(ValidationError):
        WsMessage.model_validate({"type": "gossip", "match_id": 4})


# ---------- Manifest ----------

def test_chunk_helpers():
    assert chunk_count(2500, 1000) == 3 and chunk_count(0, 1000) == 0
    assert chunk_frame_range(2, 1000, 2500) == (2000, 2500)
    with pytest.raises(ValueError):
        chunk_frame_range(3, 1000, 2500)


def test_stage_resume_logic():
    st = StageManifest(chunk_size=1000, total_chunks=3)
    assert st.next_chunk() == 0
    st.mark_chunk_done(1)
    st.mark_chunk_done(0)
    st.mark_chunk_done(0)  # marking twice is harmless
    assert st.completed_chunks == [0, 1] and st.next_chunk() == 2
    assert st.progress == pytest.approx(2 / 3)
    st.mark_chunk_done(2)
    assert st.next_chunk() is None
    with pytest.raises(ValueError):
        st.mark_chunk_done(3)
    with pytest.raises(ValidationError):
        StageManifest(total_chunks=2, completed_chunks=[2])


def test_manifest_save_and_load(tmp_path: Path):
    m = RunManifest(
        match_id=1,
        video=VideoInfo(path="raw/1/match.mp4", fps=30.0, frame_count=2500, width=1280, height=720),
        stages={StageName.BALL: StageManifest(chunk_size=1000, total_chunks=3, completed_chunks=[0])},
    )
    path = tmp_path / "manifest.json"
    save_manifest(m, path)
    loaded = load_manifest(path)
    assert loaded.stages[StageName.BALL].next_chunk() == 1
    assert loaded.video.frame_count == 2500
    assert not path.with_suffix(".json.tmp").exists()


# ---------- Exported files ----------

def test_exported_contract_files_are_up_to_date():
    """If this fails, run: .venv\\Scripts\\python scripts\\export_contracts.py"""
    out_dir = REPO_ROOT / "contracts" / "json"
    for name, text in build_contract_files().items():
        path = out_dir / name
        assert path.exists(), f"missing {path}"
        assert path.read_text(encoding="utf-8") == text, f"{name} is out of date"
