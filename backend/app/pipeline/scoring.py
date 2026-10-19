"""Module 5: game state tracker and scoring finite state machine.

Deterministic tennis scoring (ITF rules, singles): points, games, sets, deuce and
advantage, tiebreak at six games all, serve number and double faults, serve side,
server rotation, change of ends and match completion.

The score is never edited directly. It is the result of applying events
(contracts/events.py) in order, so `replay()` rebuilds the whole score history
from an event log, e.g. after a manual correction (FE-9).

Players are 1 and 2 (contracts/common.py). Player 1 starts on the near half; the
FSM also knows who is on which half after every change of ends, which Module 6
needs to turn "near/far player" into a player id.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field

from app.contracts.events import Event, EventSource, EventType
from app.contracts.game_state import GameState, MatchPhase

POINT_NAMES = ("0", "15", "30", "40")


def other(player: int) -> int:
    return 2 if player == 1 else 1


@dataclass
class MatchRules:
    best_of: int = 3  # 3 or 5
    tiebreak_points: int = 7  # tiebreak at 6-6 in every set (FE-4)
    final_set_tiebreak_points: int = 7  # 10 for a match tiebreak (Grand Slams since 2022)


@dataclass
class _State:
    points: list[int] = field(default_factory=lambda: [0, 0])  # current game or tiebreak
    games: list[int] = field(default_factory=lambda: [0, 0])  # current set
    sets_won: list[int] = field(default_factory=lambda: [0, 0])
    completed_sets: list[tuple[int, int]] = field(default_factory=list)
    server: int = 1
    serve_number: int = 1
    tiebreak_first_server: int | None = None  # set while a tiebreak is being played
    near_player: int = 1  # who is on the near half (camera side)
    started: bool = False
    winner: int | None = None
    after_event_id: str | None = None


class ScoreKeeper:
    """Applies events to the score. One instance per match."""

    def __init__(self, match_id: int, first_server: int = 1, rules: MatchRules | None = None,
                 near_player: int = 1):
        self.match_id = match_id
        self.rules = rules or MatchRules()
        if self.rules.best_of not in (3, 5):
            raise ValueError("best_of must be 3 or 5")
        self._s = _State(server=first_server, near_player=near_player)

    # ------------------------------------------------------------ queries

    @property
    def server(self) -> int:
        return self._s.server

    @property
    def receiver(self) -> int:
        return other(self._s.server)

    @property
    def serve_number(self) -> int:
        return self._s.serve_number

    @property
    def in_tiebreak(self) -> bool:
        return self._s.tiebreak_first_server is not None

    @property
    def finished(self) -> bool:
        return self._s.winner is not None

    @property
    def started(self) -> bool:
        return self._s.started

    def set_server(self, player: int) -> None:
        """Choose who serves first; only before the first point (e.g. when a clip starts mid-match)."""
        if self._s.started:
            raise RuntimeError("the server can only be set before the first point")
        self._s.server = player

    def player_on(self, half: str) -> int:
        """Player id on the "near" or "far" half right now."""
        if half not in ("near", "far"):
            raise ValueError(f"half must be 'near' or 'far', got {half!r}")
        return self._s.near_player if half == "near" else other(self._s.near_player)

    def half_of(self, player: int) -> str:
        return "near" if player == self._s.near_player else "far"

    @property
    def serve_side(self) -> str:
        """"deuce" (right of the server) or "ad"; it alternates with every point played."""
        played = sum(self._s.points)
        return "deuce" if played % 2 == 0 else "ad"

    def _is_final_set(self) -> bool:
        return sum(self._s.sets_won) == self.rules.best_of - 1

    def _tiebreak_target(self) -> int:
        return self.rules.final_set_tiebreak_points if self._is_final_set() else self.rules.tiebreak_points

    def point_display(self) -> tuple[str, str]:
        p1, p2 = self._s.points
        if self.in_tiebreak:
            return str(p1), str(p2)
        if p1 >= 3 and p2 >= 3:
            if p1 == p2:
                return "40", "40"
            return ("AD", "40") if p1 > p2 else ("40", "AD")
        return POINT_NAMES[min(p1, 3)], POINT_NAMES[min(p2, 3)]

    def state(self) -> GameState:
        s = self._s
        if s.winner is not None:
            phase = MatchPhase.FINISHED
        elif self.in_tiebreak:
            phase = MatchPhase.TIEBREAK
        elif s.started:
            phase = MatchPhase.IN_PROGRESS
        else:
            phase = MatchPhase.NOT_STARTED
        return GameState(
            match_id=self.match_id,
            after_event_id=s.after_event_id,
            points=(s.points[0], s.points[1]),
            point_display=self.point_display(),
            games=(s.games[0], s.games[1]),
            sets_won=(s.sets_won[0], s.sets_won[1]),
            completed_sets=list(s.completed_sets),
            server=s.server,
            serve_number=s.serve_number,
            serve_side=self.serve_side,
            phase=phase,
            best_of=self.rules.best_of,
            winner=s.winner,
        )

    def score_text(self) -> str:
        """Human-readable score, e.g. "6-2 3-2 40-30 (server 2)"."""
        s = self._s
        sets = " ".join(f"{a}-{b}" for a, b in s.completed_sets)
        cur = f"{s.games[0]}-{s.games[1]}"
        pts = "-".join(self.point_display())
        tb = " TB" if self.in_tiebreak else ""
        return f"{sets} {cur} {pts}{tb} (server {s.server})".strip()

    # ------------------------------------------------------------ transitions

    def apply(self, event: Event) -> GameState | None:
        """Apply one event. Returns the new state when the event changed the score or serve, else None."""
        s = self._s
        if s.winner is not None:
            return None
        s.started = True
        t = event.type

        if event.ends_point:
            if event.point_winner is None:  # guaranteed by the contract; kept for type checkers
                return None
            self._award_point(event.point_winner)
        elif t in (EventType.FAULT, EventType.NET_FAULT):
            if s.serve_number == 1:
                s.serve_number = 2
            else:  # second fault on the same point = double fault (FE-6)
                self._award_point(self.receiver)
        elif t == EventType.LET:
            return None  # the serve is replayed; nothing changes
        else:
            return None  # in_out_call of a ball that stayed in play
        s.after_event_id = event.event_id
        return self.state()

    def point_won_by(self, player: int) -> GameState:
        """Award a point directly (testing and manual scoring)."""
        if self._s.winner is None:
            self._s.started = True
            self._award_point(player)
        return self.state()

    def _award_point(self, winner: int) -> None:
        s = self._s
        i, j = winner - 1, other(winner) - 1
        s.serve_number = 1
        s.points[i] += 1
        if self.in_tiebreak:
            played = sum(s.points)
            target = self._tiebreak_target()
            if s.points[i] >= target and s.points[i] - s.points[j] >= 2:
                self._win_game(winner, tiebreak=True)  # ends change there, as after any odd game
            else:
                if played % 6 == 0:  # ends change after every six points of a tiebreak
                    self._change_ends()
                # Server changes after the first point, then after every two points.
                first = s.tiebreak_first_server
                s.server = first if ((played + 1) // 2) % 2 == 0 else other(first)
            return
        if s.points[i] >= 4 and s.points[i] - s.points[j] >= 2:
            self._win_game(winner, tiebreak=False)

    def _change_ends(self) -> None:
        self._s.near_player = other(self._s.near_player)

    def _win_game(self, winner: int, tiebreak: bool) -> None:
        s = self._s
        i, j = winner - 1, other(winner) - 1
        s.points = [0, 0]
        s.games[i] += 1
        played = sum(s.games)
        if played % 2 == 1:  # ends change after every odd game of a set (the tiebreak counts as one game)
            self._change_ends()

        if tiebreak:
            # The player who received first in the tiebreak serves the next game.
            s.server = other(s.tiebreak_first_server)
            s.tiebreak_first_server = None
        else:
            s.server = other(s.server)

        g_w, g_l = s.games[i], s.games[j]
        if tiebreak or (g_w >= 6 and g_w - g_l >= 2):
            self._win_set(winner)
        elif g_w == 6 and g_l == 6:
            s.tiebreak_first_server = s.server

    def _win_set(self, winner: int) -> None:
        s = self._s
        s.completed_sets.append((s.games[0], s.games[1]))
        s.sets_won[winner - 1] += 1
        s.games = [0, 0]
        if s.sets_won[winner - 1] > self.rules.best_of // 2:
            s.winner = winner


def active_events(events: Iterable[Event]) -> list[Event]:
    """Events that count: a manual correction replaces the event it supersedes. Sorted by time."""
    events = list(events)
    replaced = {e.supersedes for e in events if e.source == EventSource.MANUAL and e.supersedes}
    kept = [e for e in events if e.event_id not in replaced]
    return sorted(kept, key=lambda e: (e.t_ms, e.frame_idx))


def replay(events: Iterable[Event], match_id: int, first_server: int = 1, rules: MatchRules | None = None,
           near_player: int = 1) -> tuple[ScoreKeeper, list[GameState]]:
    """Rebuild the score from an event log (FE-9). Returns the final keeper and every state change."""
    keeper = ScoreKeeper(match_id, first_server, rules, near_player)
    history = [keeper.state()]
    for e in active_events(events):
        st = keeper.apply(e)
        if st is not None:
            history.append(st)
    return keeper, history
