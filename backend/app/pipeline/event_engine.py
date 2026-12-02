"""Module 6: event detection engine with gatekeeper.

Turns the vision tracks (ball with refined bounces, court, players) and the racket
hits into match events (contracts/events.py), and feeds them to the scoring FSM
(Module 5), which in turn tells this module who serves, the serve number and the
serve side, and which player is on which half.

1. Points. Hits are grouped into points: a new point starts after a camera cut or
   when no hit happens for POINT_GAP_S. The first hit of a point is the serve if the
   hitter stands at the baseline; otherwise the clip started mid-rally.
2. Shots. Each hit is followed by the first bounce before the next hit (if any).
3. Serve. Its bounce is called against the service box (cross-court, by serve side):
   clearly out -> FAULT (DOUBLE_FAULT on a second serve); into the net -> NET_FAULT;
   in and not returned -> ACE.
4. End of the rally (the last shot of the point). Bounce on the opponent's half:
   clearly out -> UNFORCED_ERROR by the hitter, in -> WINNER for the hitter.
   No bounce and the ball never crossed the net -> UNFORCED_ERROR (into the net).
   Bounces of shots that were returned are not judged: a returned ball was in.
5. Gatekeeper (FE-10): every candidate needs >= 2 s since the last accepted event,
   the ball seen in >= 40% and both players in >= 50% of the last 20 frames.
   Rejected candidates are logged with the measured values (FE-11).

0. Play only (TS-10, Phase 5): hits and bounces in frames that are not play (replays, close-ups,
   crowd shots; frames.parquet is_play, see play.py) are dropped before anything else.

A shot whose bounce was not seen (e.g. hidden behind the player) but that was
returned from the baseline is recorded in `details` as an inferred bounce; it does
not change the score. LET (ball clipping the net on a serve) needs net-contact
detection, which the vision stack does not provide; it is not detected.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from app import storage
from app.config import Settings
from app.contracts.common import Point2D
from app.contracts.court import SERVICE_LINE_Y_M
from app.contracts.events import Event, EventType, GateRejection
from app.contracts.tracks import read_track
from app.pipeline.bounce_rules import HIT_MAX_JUMP_PX_720P, Hit, _box_distance, clean_hits, detect_hits
from app.pipeline.court import homography_from_row
from app.pipeline.geometry import apply_homography
from app.pipeline.line_calls import (
    SINGLES_COURT,
    LineCall,
    behind_baseline,
    bounce_uncertainty,
    call_ball,
    half_of,
    service_box,
)
from app.pipeline.scoring import ScoreKeeper, other
from app.storage import track_path

logger = logging.getLogger(__name__)

POINT_GAP_S = 3.0  # no hit for this long ends a point
END_OF_CLIP_GUARD_S = 1.5  # a point whose last hit is this close to the end of the shot may not be over
SERVE_BASELINE_MARGIN_M = 1.5  # a server stands within this distance of (or behind) the baseline
REACH_M = 2.0  # FE-6: an opponent further than this from the landing point could not reach the ball
OUTCOME_WINDOW_S = 1.5  # after the last hit, look this long for the bounce / the ball crossing the net
SERVE_FLIGHT_S = 1.5  # a serve bounces within this time after the hit
SERVE_BOX_MARGIN_M = 1.5  # a serve lands within this distance of the service boxes
SERVER_REACH = 1.5  # ball-to-server distance (in box heights) at the serve
SERVE_RISE_S = 0.27  # after the serve contact the ball leaves the server quickly...
SERVE_MIN_MOVE_PX_720P = {"near": 30.0, "far": 15.0}  # ...by at least this much on screen (far looks smaller)
SERVE_SIDE_MIN_X_M = 0.15  # a server this far from the centre mark shows the serve side

# Gatekeeper (FE-10); tuned on the evaluation footage.
GATE_MIN_GAP_S = 2.0
GATE_WINDOW_FRAMES = 20
GATE_MIN_BALL_RATIO = 0.4
GATE_MIN_PLAYERS_RATIO = 0.5

EVENTS_NAME = storage.EVENTS_NAME
REJECTIONS_NAME = storage.GATE_REJECTIONS_NAME
STATES_NAME = storage.GAME_STATES_NAME


@dataclass
class Bounce:
    frame_idx: int
    x_px: float
    y_px: float
    position_m: tuple[float, float] | None
    estimated: bool  # position estimated across a gap (rule R5), not seen

    @property
    def half(self) -> str | None:
        return None if self.position_m is None else half_of(self.position_m)


@dataclass
class Shot:
    hit: Hit
    bounce: Bounce | None  # first bounce after the hit and before the next hit


@dataclass
class PointClip:
    shots: list[Shot]
    segment_id: int
    complete: bool  # False when the shot/clip ends right after the last hit (point may continue)
    notes: list[str] = field(default_factory=list)


@dataclass
class Tracks:
    """All per-frame data the engine needs, indexed by frame."""

    ball: pd.DataFrame
    court: pd.DataFrame
    players: pd.DataFrame
    segment_ids: np.ndarray
    fps: float
    frame_height: int
    # frames.parquet is_play per frame (Phase 5); None = not classified, every frame is play.
    is_play: np.ndarray | None = None

    def __post_init__(self) -> None:
        if self.is_play is None:
            self.is_play = np.ones(len(self.segment_ids), dtype=bool)
        self.ball_by = self.ball.set_index("frame_idx")
        self.court_by = self.court.set_index("frame_idx")
        self.players_by_half = {h: g.set_index("frame_idx") for h, g in self.players.groupby("court_half")}
        self.last_frame = int(self.ball["frame_idx"].max())

    def t_ms(self, frame: int) -> int:
        return int(self.ball_by.at[frame, "t_ms"])

    def to_metres(self, frame: int) -> np.ndarray | None:
        return homography_from_row(self.court_by.loc[frame]) if frame in self.court_by.index else None

    def player(self, half: str, frame: int) -> pd.Series | None:
        g = self.players_by_half.get(half)
        return None if g is None or frame not in g.index else g.loc[frame]

    def in_play(self, frame: int) -> bool:
        return bool(self.is_play[frame])

    def segment_end(self, frame: int) -> int:
        frames = np.flatnonzero(self.segment_ids == self.segment_ids[frame])
        return int(frames.max())


# ---------------------------------------------------------------- building points


def play_only(hits: list[Hit], bounces: list[Bounce], tracks: Tracks) -> tuple[list[Hit], list[Bounce]]:
    """TS-10: drop hits and bounces in non-play frames, so replays and cut-aways never form points."""
    kept_hits = [h for h in hits if tracks.in_play(h.frame_idx)]
    kept_bounces = [b for b in bounces if tracks.in_play(b.frame_idx)]
    dropped = (len(hits) - len(kept_hits), len(bounces) - len(kept_bounces))
    if any(dropped):
        logger.info("ignored outside play: %d hits, %d bounces", *dropped)
    return kept_hits, kept_bounces


def build_bounces(tracks: Tracks) -> list[Bounce]:
    out = []
    for r in tracks.ball[tracks.ball["is_bounce"]].itertuples(index=False):
        f = int(r.frame_idx)
        to_m = tracks.to_metres(f)
        pos = None
        if to_m is not None and not np.isnan(r.x):
            p = apply_homography(to_m, np.array([[r.x, r.y]]))[0]
            pos = (float(p[0]), float(p[1]))
        out.append(Bounce(f, float(r.x), float(r.y), pos, bool(r.interpolated) and not bool(r.visible)))
    return out


def missed_serve(first: Hit, earliest: int, bounces: list[Bounce], tracks: Tracks) -> Hit | None:
    """A serve the hit detector missed (its 5-frame smoothing can flatten the short toss peak). It shows
    as a bounce in a service-box area before the point's first hit, with a player at the baseline on the
    other half. The contact is found on the raw ball path near that player: for a near server the ball's
    lowest point on screen followed by a fast rise, for a far server its highest point followed by a drop.
    """
    b = next((b for b in bounces if earliest < b.frame_idx < first.frame_idx and b.position_m is not None), None)
    if b is None or abs(b.position_m[1]) > SERVICE_LINE_Y_M + SERVE_BOX_MARGIN_M:
        return None
    server_half = "far" if b.half == "near" else "near"
    start = max(earliest + 1, b.frame_idx - round(SERVE_FLIGHT_S * tracks.fps))
    rise = max(1, round(SERVE_RISE_S * tracks.fps))
    min_move = SERVE_MIN_MOVE_PX_720P[server_half] * tracks.frame_height / 720.0
    ys = tracks.ball_by["y"].where(tracks.ball_by["visible"])
    sign = 1.0 if server_half == "near" else -1.0  # near: lowest point = largest y
    contacts = []
    for f in range(start, b.frame_idx):
        p = tracks.player(server_half, f)
        if p is None or f not in ys.index or pd.isna(ys[f]):
            continue
        y = sign * ys[f]
        around = sign * ys.reindex(range(f - 2, f + 3)).dropna()
        after = sign * ys.reindex(range(f + 1, f + rise + 1)).dropna()
        if after.empty or y < around.max():
            continue
        x = float(tracks.ball_by.at[f, "x"])
        if y - after.min() >= min_move and _box_distance(p, x, float(ys[f])) <= SERVER_REACH:
            contacts.append(f)
    if not contacts:
        return None
    frame = contacts[-1]
    p = tracks.player(server_half, frame)
    if p is None or pd.isna(p["court_y"]) or not behind_baseline(float(p["court_y"]), SERVE_BASELINE_MARGIN_M):
        return None
    return Hit(frame, server_half)


def build_points(hits: list[Hit], bounces: list[Bounce], tracks: Tracks) -> list[PointClip]:
    gap = round(POINT_GAP_S * tracks.fps)
    guard = round(END_OF_CLIP_GUARD_S * tracks.fps)
    groups: list[list[Hit]] = []
    for h in hits:
        prev = groups[-1][-1] if groups else None
        if prev is None or tracks.segment_ids[h.frame_idx] != tracks.segment_ids[prev.frame_idx] \
                or h.frame_idx - prev.frame_idx > gap:
            groups.append([h])
        else:
            groups[-1].append(h)
    points = []
    previous_end = -1
    for g in groups:
        notes = []
        if tracks.segment_ids[max(previous_end, 0)] != tracks.segment_ids[g[0].frame_idx]:
            previous_end = -1
        earliest = max(previous_end, g[0].frame_idx - gap)
        serve = missed_serve(g[0], earliest, bounces, tracks)
        if serve is not None:
            g = [serve, *g]
            notes.append(f"serve at frame {serve.frame_idx} found from its bounce")
            if serve.side == g[1].side:
                notes.append("the return of serve was not detected")
        previous_end = g[-1].frame_idx
        shots = []
        for k, h in enumerate(g):
            end = g[k + 1].frame_idx if k + 1 < len(g) else h.frame_idx + round(OUTCOME_WINDOW_S * tracks.fps)
            b = next((b for b in bounces if h.frame_idx < b.frame_idx < end), None)
            shots.append(Shot(h, b))
        last = g[-1].frame_idx
        complete = tracks.segment_end(last) - last > guard
        points.append(PointClip(shots, int(tracks.segment_ids[g[0].frame_idx]), complete, notes))
    return points


def ball_path_after(tracks: Tracks, hit: Hit, until: int) -> pd.DataFrame:
    """Detections of the ball after `hit` while its path is continuous; stops at the first jump
    (after a point the tracker can jump to another ball, e.g. one near a player)."""
    seg = tracks.ball_by.loc[hit.frame_idx + 1: until]
    seg = seg[seg["visible"] & seg["x"].notna()]
    keep, last = [], None
    link = HIT_MAX_JUMP_PX_720P * tracks.frame_height / 720.0
    for f, r in seg.iterrows():
        if last is not None and np.hypot(r["x"] - last[1], r["y"] - last[2]) > link * (f - last[0]):
            break
        keep.append(f)
        last = (f, r["x"], r["y"])
    return seg.loc[keep]


def ball_crossed_net(tracks: Tracks, hit: Hit, until: int) -> bool | None:
    """Did the ball get past the net line (in the image) after `hit`? None when the ball was not seen."""
    seg = ball_path_after(tracks, hit, until)
    if seg.empty:
        return None
    nets = tracks.court_by.reindex(seg.index)[["net_y1", "net_y2"]].mean(axis=1)
    ok = nets.notna()
    if not ok.any():
        return None
    ys, nets = seg["y"][ok], nets[ok]
    return bool((ys > nets).any()) if hit.side == "far" else bool((ys < nets).any())


# ---------------------------------------------------------------- the engine


class EventEngine:
    def __init__(self, match_id: int, tracks: Tracks, keeper: ScoreKeeper):
        self.match_id = match_id
        self.tracks = tracks
        self.keeper = keeper
        self.events: list[Event] = []
        self.rejections: list[GateRejection] = []
        self.states = [keeper.state()]
        self.inferred_bounces: list[dict] = []
        self.points: list[PointClip] = []
        self._last_accepted_ms: int | None = None

    # ---------------- gatekeeper (FE-10, FE-11)

    def _gate(self, event: Event) -> bool:
        tr, f = self.tracks, event.frame_idx
        window = range(max(0, f - GATE_WINDOW_FRAMES), f)
        ball = tr.ball_by.reindex(window)
        ball_ratio = float((ball["visible"].fillna(False).astype(bool)).mean()) if len(window) else 0.0
        both = [tr.player("near", i) is not None and tr.player("far", i) is not None for i in window]
        players_ratio = float(np.mean(both)) if both else 0.0
        since = (event.t_ms - self._last_accepted_ms) / 1000.0 if self._last_accepted_ms is not None else 1e9
        failed = []
        if since < GATE_MIN_GAP_S:
            failed.append("timing")
        if ball_ratio < GATE_MIN_BALL_RATIO:
            failed.append("ball_continuity")
        if players_ratio < GATE_MIN_PLAYERS_RATIO:
            failed.append("player_presence")
        if failed:
            self.rejections.append(GateRejection(
                match_id=self.match_id, candidate_type=event.type, frame_idx=f, t_ms=event.t_ms,
                failed_checks=failed,
                measurements={"seconds_since_last": round(min(since, 1e6), 3), "ball_visible_ratio": ball_ratio,
                              "players_present_ratio": players_ratio},
                thresholds={"min_seconds_between": GATE_MIN_GAP_S, "min_ball_ratio": GATE_MIN_BALL_RATIO,
                            "min_players_ratio": GATE_MIN_PLAYERS_RATIO, "window_frames": GATE_WINDOW_FRAMES},
            ))
            return False
        return True

    def _emit(self, **kw) -> Event | None:
        frame = kw["frame_idx"]
        event = Event(match_id=self.match_id, t_ms=self.tracks.t_ms(frame), **kw)
        if not self._gate(event):
            return None
        self._last_accepted_ms = event.t_ms
        self.events.append(event)
        st = self.keeper.apply(event)
        if st is not None:
            self.states.append(st)
        return event

    # ---------------- helpers

    def _call(self, b: Bounce, area: np.ndarray) -> LineCall | None:
        to_m = self.tracks.to_metres(b.frame_idx)
        if b.position_m is None or to_m is None:
            return None
        unc = bounce_uncertainty(to_m, b.x_px, b.y_px, b.estimated)
        return call_ball(b.position_m, area, unc)

    def _location(self, b: Bounce) -> dict:
        loc = {"location_px": Point2D(x=b.x_px, y=b.y_px)}
        if b.position_m is not None:
            loc["location_m"] = Point2D(x=b.position_m[0], y=b.position_m[1])
        return loc

    @staticmethod
    def _call_details(c: LineCall | None, b: Bounce | None) -> dict:
        d: dict = {}
        if b is not None:
            d["bounce_estimated"] = b.estimated
        if c is not None:
            d.update(margin_m=round(c.margin_m, 3), uncertainty_m=round(c.uncertainty_m, 3), close_call=c.close)
        return d

    def _opponent_reach(self, b: Bounce, hitter_side: str) -> float | None:
        p = self.tracks.player(other_half(hitter_side), b.frame_idx)
        if p is None or b.position_m is None or pd.isna(p["court_x"]):
            return None
        return float(np.hypot(p["court_x"] - b.position_m[0], p["court_y"] - b.position_m[1]))

    def _is_serve(self, shot: Shot) -> bool:
        p = self.tracks.player(shot.hit.side, shot.hit.frame_idx)
        if p is None or pd.isna(p["court_y"]):
            return False
        return behind_baseline(float(p["court_y"]), SERVE_BASELINE_MARGIN_M)

    # ---------------- per point

    def process(self, points: list[PointClip]) -> None:
        for point in points:
            if self.keeper.finished:
                break
            self._process_point(point)

    def _process_point(self, point: PointClip) -> None:
        shots = point.shots
        first = shots[0]
        serve = self._is_serve(first)
        if serve and not self.keeper.started:
            # First serve of the clip: the server is whoever stands on that half.
            self.keeper.set_server(self.keeper.player_on(first.hit.side))
        if serve and self.keeper.player_on(first.hit.side) != self.keeper.server:
            point.notes.append("serve by the non-server; serve checks skipped")
            serve = False

        if serve:
            if self._judge_serve(first, returned=len(shots) > 1, complete=point.complete):
                return
        else:
            point.notes.append("point started before the clip (no serve seen)")

        for shot, nxt in zip(shots[:-1], shots[1:], strict=True):  # every returned shot was in
            self._note_returned_shot(shot, nxt)
        if len(shots) > 1 or not serve:
            if point.complete:
                self._judge_last_shot(shots[-1])
            else:
                point.notes.append("clip ends during the rally; outcome not judged")

    def _note_returned_shot(self, shot: Shot, nxt: Shot) -> None:
        """A returned ball was in; if its bounce was not seen but the returner stood at the baseline, infer it."""
        if shot.bounce is not None:
            return
        p = self.tracks.player(nxt.hit.side, nxt.hit.frame_idx)
        if p is not None and not pd.isna(p["court_y"]) and behind_baseline(float(p["court_y"])):
            self.inferred_bounces.append({"after_hit": shot.hit.frame_idx, "before_hit": nxt.hit.frame_idx,
                                          "half": nxt.hit.side, "call": "in"})

    def _judge_serve(self, serve: Shot, returned: bool, complete: bool) -> bool:
        """Emit the serve outcome; returns True when the point (or this serve) is over."""
        k, tr = self.keeper, self.tracks
        server_half = serve.hit.side
        server = k.player_on(server_half)
        p = tr.player(server_half, serve.hit.frame_idx)
        side = k.serve_side
        if p is not None and not pd.isna(p["court_x"]) and abs(p["court_x"]) > SERVE_SIDE_MIN_X_M:
            stands_right = (p["court_x"] > 0) == (server_half == "near")
            side = "deuce" if stands_right else "ad"
        base = {"player_id": server, "serve_number": k.serve_number}
        b = serve.bounce
        details = {"serve_side": side}

        if b is not None and b.half == other_half(server_half):
            c = self._call(b, service_box(server_half, side))
            details.update(self._call_details(c, b))
            if c is not None and c.call == "out":
                self._fault(serve, base, details, location=self._location(b), call="out")
                return True
            if not returned:
                if not complete:
                    return True
                reach = self._opponent_reach(b, server_half)
                details["receiver_distance_m"] = None if reach is None else round(reach, 2)
                self._emit(type=EventType.ACE, frame_idx=b.frame_idx, ends_point=True, point_winner=server,
                           call="in", confidence=0.9 if (reach or 0) > REACH_M else 0.7, details=details,
                           **self._location(b), **base)
                return True
            return False
        if b is not None and b.half == server_half:  # hit the net and dropped back
            details["reason"] = "net"
            self._fault(serve, base, details, location=self._location(b), net=True)
            return True
        if not returned:
            crossed = ball_crossed_net(tr, serve.hit, serve.hit.frame_idx + round(OUTCOME_WINDOW_S * tr.fps))
            if crossed is False and complete:
                details["reason"] = "net"
                self._fault(serve, base, details, net=True)
                return True
        return False  # returned: the serve was in, even if its bounce was not seen

    def _fault(self, serve: Shot, base: dict, details: dict, location: dict | None = None,
               call: str | None = None, net: bool = False) -> None:
        k = self.keeper
        frame = serve.bounce.frame_idx if serve.bounce is not None else serve.hit.frame_idx
        if k.serve_number == 2:
            self._emit(type=EventType.DOUBLE_FAULT, frame_idx=frame, ends_point=True, point_winner=k.receiver,
                       call=call, details=details, **(location or {}), **base)
        else:
            self._emit(type=EventType.NET_FAULT if net else EventType.FAULT, frame_idx=frame, call=call,
                       details=details, **(location or {}), **base)

    def _judge_last_shot(self, shot: Shot) -> None:
        tr, k = self.tracks, self.keeper
        side = shot.hit.side
        hitter = k.player_on(side)
        b = shot.bounce
        if b is not None and b.half == other_half(side):
            c = self._call(b, SINGLES_COURT)
            details = self._call_details(c, b)
            if c is not None and c.call == "out":
                self._emit(type=EventType.UNFORCED_ERROR, frame_idx=b.frame_idx, player_id=hitter, ends_point=True,
                           point_winner=other(hitter), call="out", details=details, **self._location(b))
            else:
                reach = self._opponent_reach(b, side)
                details["opponent_distance_m"] = None if reach is None else round(reach, 2)
                conf = 0.9 if reach is not None and reach > REACH_M else 0.6
                self._emit(type=EventType.WINNER, frame_idx=b.frame_idx, player_id=hitter, ends_point=True,
                           point_winner=hitter, call="in", confidence=conf, details=details, **self._location(b))
            return
        until = shot.hit.frame_idx + round(OUTCOME_WINDOW_S * tr.fps)
        crossed = ball_crossed_net(tr, shot.hit, until)
        if (b is not None and b.half == side) or crossed is False:
            last_seen = ball_path_after(tr, shot.hit, until)
            frame = int(last_seen.index.max()) if not last_seen.empty else shot.hit.frame_idx
            self._emit(type=EventType.UNFORCED_ERROR, frame_idx=frame, player_id=hitter, ends_point=True,
                       point_winner=other(hitter), details={"reason": "net"})
        # else: the ball crossed but its bounce was not seen - not enough evidence to score the point


def other_half(half: str) -> str:
    return "far" if half == "near" else "near"


# ---------------------------------------------------------------- running on a match


def load_tracks(settings: Settings, match_id: int) -> Tracks:
    from app.pipeline.stages import load_match_manifest

    d, m = settings.data_dir, match_id
    video = load_match_manifest(settings, m).video
    frames = read_track(track_path(d, m, "frames"), "frames")
    return Tracks(
        ball=read_track(track_path(d, m, "ball"), "ball"),
        court=read_track(track_path(d, m, "court"), "court"),
        players=read_track(track_path(d, m, "players"), "players"),
        segment_ids=frames["segment_id"].to_numpy(),
        fps=video.fps,
        frame_height=video.height,
        is_play=frames["is_play"].to_numpy(dtype=bool),
    )


def load_hits(settings: Settings, match_id: int, tracks: Tracks) -> list[Hit]:
    """The racket hits found by the bounce rules (bounce_report.json), or detected again if missing."""
    report = track_path(settings.data_dir, match_id, "ball").with_name("bounce_report.json")
    if report.exists():
        return [Hit(int(h["frame_idx"]), h["side"]) for h in json.loads(report.read_text())["hits"]]
    hits = detect_hits(tracks.ball, tracks.players, tracks.segment_ids, tracks.fps, tracks.frame_height)
    return clean_hits(hits, tracks.ball, tracks.court, tracks.segment_ids, tracks.fps, tracks.players)[0]


def _write_jsonl(path: Path, rows: list) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text("".join(r.model_dump_json() + "\n" for r in rows), encoding="utf-8")
    tmp.replace(path)


def run_events(settings: Settings, match_id: int, keeper: ScoreKeeper | None = None) -> EventEngine:
    """Modules 6 + 5 on a processed match. Writes events.jsonl, gate_rejections.jsonl and game_states.jsonl.

    [CHANGE orchestrator 2026-12-01] Recorded in the manifest as the EVENTS stage (refinement 2).
    """
    from app.contracts.manifest import StageName
    from app.pipeline.stages import record_step

    with record_step(settings, match_id, StageName.EVENTS, output=EVENTS_NAME):
        tracks = load_tracks(settings, match_id)
        hits = load_hits(settings, match_id, tracks)
        engine = EventEngine(match_id, tracks, keeper or ScoreKeeper(match_id))
        hits, bounces = play_only(hits, build_bounces(tracks), tracks)
        points = build_points(hits, bounces, tracks)
        engine.points = points
        engine.process(points)
        folder = track_path(settings.data_dir, match_id, "ball").parent
        _write_jsonl(folder / EVENTS_NAME, engine.events)
        _write_jsonl(folder / REJECTIONS_NAME, engine.rejections)
        _write_jsonl(folder / STATES_NAME, engine.states)
    logger.info("match %s: %d points, %d events, %d rejected, score %s", match_id, len(points),
                len(engine.events), len(engine.rejections), engine.keeper.score_text())
    return engine
