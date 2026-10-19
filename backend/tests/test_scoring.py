"""Module 5: scoring FSM, tested on synthetic point sequences (no video needed)."""

import pytest

from app.contracts.events import Event, EventSource, EventType
from app.contracts.game_state import GameState, MatchPhase
from app.pipeline.scoring import MatchRules, ScoreKeeper, active_events, replay

MATCH = 1


def win_points(k: ScoreKeeper, player: int, n: int) -> None:
    for _ in range(n):
        k.point_won_by(player)


def win_games(k: ScoreKeeper, player: int, n: int) -> None:
    for _ in range(n):
        win_points(k, player, 4)


def ev(t: EventType, frame: int, winner: int | None = None, **kw) -> Event:
    return Event(match_id=MATCH, type=t, frame_idx=frame, t_ms=frame * 33, ends_point=winner is not None,
                 point_winner=winner, **kw)


# ---------------------------------------------------------------- points and games (FE-2, FE-3)


def test_point_names_and_game():
    k = ScoreKeeper(MATCH)
    assert k.state().phase == MatchPhase.NOT_STARTED
    names = []
    for _ in range(3):
        k.point_won_by(1)
        names.append(k.point_display())
    assert names == [("15", "0"), ("30", "0"), ("40", "0")]
    k.point_won_by(1)
    st = k.state()
    assert st.games == (1, 0) and st.points == (0, 0) and st.phase == MatchPhase.IN_PROGRESS
    assert st.server == 2  # serve passes to the other player after every game


def test_deuce_and_advantage():
    k = ScoreKeeper(MATCH)
    for _ in range(3):
        k.point_won_by(1)
        k.point_won_by(2)
    assert k.point_display() == ("40", "40")
    k.point_won_by(2)
    assert k.point_display() == ("40", "AD")
    k.point_won_by(1)  # back to deuce
    assert k.point_display() == ("40", "40") and k.state().games == (0, 0)
    k.point_won_by(1)
    k.point_won_by(1)  # advantage, then game
    assert k.state().games == (1, 0)


def test_serve_side_alternates_every_point():
    k = ScoreKeeper(MATCH)
    sides = []
    for _ in range(4):
        sides.append(k.serve_side)
        k.point_won_by(2)
    assert sides == ["deuce", "ad", "deuce", "ad"]
    assert k.serve_side == "deuce"  # new game starts on the deuce side


# ---------------------------------------------------------------- sets, tiebreak (FE-4), match


def test_set_needs_two_games_lead():
    k = ScoreKeeper(MATCH)
    for _ in range(5):
        win_games(k, 1, 1)
        win_games(k, 2, 1)
    win_games(k, 1, 1)  # 6-5: not a set yet
    assert k.state().games == (6, 5) and k.state().sets_won == (0, 0)
    win_games(k, 1, 1)  # 7-5
    st = k.state()
    assert st.sets_won == (1, 0) and st.completed_sets == [(7, 5)] and st.games == (0, 0)


def _to_tiebreak(k: ScoreKeeper) -> None:
    for _ in range(6):
        win_games(k, 1, 1)
        win_games(k, 2, 1)


def test_tiebreak_starts_at_six_all_and_needs_two_points():
    k = ScoreKeeper(MATCH)
    _to_tiebreak(k)
    st = k.state()
    assert st.games == (6, 6) and st.phase == MatchPhase.TIEBREAK and k.in_tiebreak
    for _ in range(6):
        k.point_won_by(1)
        k.point_won_by(2)
    assert k.point_display() == ("6", "6")
    k.point_won_by(2)  # 6-7: not enough
    assert k.in_tiebreak
    k.point_won_by(2)  # 6-8
    st = k.state()
    assert not k.in_tiebreak and st.completed_sets == [(6, 7)] and st.sets_won == (0, 1)


def test_tiebreak_server_order_and_next_set_server():
    k = ScoreKeeper(MATCH, first_server=1)
    _to_tiebreak(k)  # 12 games: player 1 serves the tiebreak's first point
    servers = []
    for _ in range(7):
        servers.append(k.server)
        k.point_won_by(1)
    assert servers == [1, 2, 2, 1, 1, 2, 2]  # A, then BB, AA, BB ...
    assert k.state().completed_sets == [(7, 6)]
    assert k.server == 2  # the player who received first in the tiebreak serves next


def test_match_best_of_three_and_five():
    k = ScoreKeeper(MATCH)
    win_games(k, 2, 6)
    win_games(k, 2, 6)
    st = k.state()
    assert st.phase == MatchPhase.FINISHED and st.winner == 2 and st.completed_sets == [(0, 6), (0, 6)]
    assert k.point_won_by(1).sets_won == (0, 2)  # nothing changes after the match

    k5 = ScoreKeeper(MATCH, rules=MatchRules(best_of=5))
    for _ in range(2):
        win_games(k5, 1, 6)
    assert not k5.finished
    win_games(k5, 1, 6)
    assert k5.state().winner == 1


def test_final_set_match_tiebreak_to_ten():
    k = ScoreKeeper(MATCH, rules=MatchRules(best_of=3, final_set_tiebreak_points=10))
    win_games(k, 1, 6)
    win_games(k, 2, 6)
    _to_tiebreak(k)
    win_points(k, 1, 7)
    assert k.in_tiebreak  # 7-0 is not enough in a ten-point tiebreak
    win_points(k, 1, 3)
    assert k.state().winner == 1 and k.state().completed_sets[-1] == (7, 6)


# ---------------------------------------------------------------- serve number, faults (FE-5, FE-6)


def test_fault_then_double_fault():
    k = ScoreKeeper(MATCH, first_server=1)
    assert k.apply(ev(EventType.FAULT, 10)).serve_number == 2
    st = k.apply(ev(EventType.FAULT, 20))  # second fault on the same point
    assert st.points == (0, 1) and st.serve_number == 1  # point to the receiver, serve number reset


def test_double_fault_event_and_let():
    k = ScoreKeeper(MATCH, first_server=2)
    assert k.apply(ev(EventType.LET, 5)) is None  # serve replayed, nothing changes
    k.apply(ev(EventType.FAULT, 10))
    st = k.apply(ev(EventType.DOUBLE_FAULT, 20, winner=1))
    assert st.points == (1, 0) and st.serve_number == 1


def test_net_fault_counts_as_fault():
    k = ScoreKeeper(MATCH)
    k.apply(ev(EventType.NET_FAULT, 10))
    assert k.serve_number == 2


def test_in_out_call_in_play_does_not_change_the_score():
    k = ScoreKeeper(MATCH)
    assert k.apply(ev(EventType.IN_OUT_CALL, 10, call="in")) is None
    assert k.state().points == (0, 0)


def test_point_ending_events_award_the_point():
    k = ScoreKeeper(MATCH)
    for t, winner in [(EventType.ACE, 1), (EventType.WINNER, 2), (EventType.UNFORCED_ERROR, 1)]:
        st = k.apply(ev(t, 10, winner=winner))
        assert st.after_event_id is not None
    assert k.point_display() == ("30", "15")


# ---------------------------------------------------------------- change of ends (FE-7)


def test_change_of_ends_after_odd_games():
    k = ScoreKeeper(MATCH)
    near = [k.player_on("near")]
    for _ in range(4):
        win_games(k, 1, 1)
        near.append(k.player_on("near"))
    assert near == [1, 2, 2, 1, 1]  # change after games 1 and 3
    assert k.half_of(1) == "near" and k.player_on("far") == 2


def test_change_of_ends_in_tiebreak_every_six_points():
    k = ScoreKeeper(MATCH)
    _to_tiebreak(k)  # 12 games: ends changed 6 times -> player 1 near again
    assert k.player_on("near") == 1
    win_points(k, 1, 3)
    win_points(k, 2, 3)  # 6 points played
    assert k.player_on("near") == 2


# ---------------------------------------------------------------- game state JSON (FE-8), replay (FE-9)


def test_state_is_a_valid_contract():
    k = ScoreKeeper(MATCH)
    win_points(k, 1, 2)
    st = GameState.model_validate_json(k.state().model_dump_json())
    assert st.point_display == ("30", "0") and st.serve_side == "deuce"
    assert "30-0" in k.score_text()


def test_replay_applies_manual_corrections():
    e1 = ev(EventType.ACE, 10, winner=1)
    e2 = ev(EventType.UNFORCED_ERROR, 50, winner=2)
    fix = Event(match_id=MATCH, type=EventType.WINNER, frame_idx=50, t_ms=50 * 33, ends_point=True,
                point_winner=1, source=EventSource.MANUAL, supersedes=e2.event_id)
    keeper, history = replay([e2, e1], MATCH)
    assert keeper.point_display() == ("15", "15") and len(history) == 3
    keeper, _ = replay([e1, e2, fix], MATCH)
    assert keeper.point_display() == ("30", "0")  # the correction replaced e2
    assert [e.event_id for e in active_events([e2, fix, e1])] == [e1.event_id, fix.event_id]


def test_invalid_rules_are_rejected():
    with pytest.raises(ValueError):
        ScoreKeeper(MATCH, rules=MatchRules(best_of=4))
    with pytest.raises(ValueError):
        ScoreKeeper(MATCH).player_on("left")
