"""Module 6: line calls and the event engine on synthetic points seen through a known camera."""

import numpy as np
import pandas as pd
import pytest

from app.contracts.court import KEYPOINTS_M, SINGLES_HALF_WIDTH_M
from app.contracts.events import EventType
from app.pipeline.bounce_rules import Hit
from app.pipeline.court import court_row
from app.pipeline.event_engine import Bounce, EventEngine, PointClip, Shot, Tracks
from app.pipeline.geometry import REF_TO_METRES, apply_homography
from app.pipeline.line_calls import SINGLES_COURT, call_ball, service_box
from app.pipeline.players import Candidate, player_row, rows_to_frame
from app.pipeline.scoring import ScoreKeeper
from app.pipeline.video import frame_times_ms

FPS = 30.0
N = 900
CAMERA = np.array([[60.0, -8.0, 640.0], [0.0, -14.0, 420.0], [0.0, -0.012, 1.0]])  # metres -> pixels


def px(x_m: float, y_m: float) -> tuple[float, float]:
    p = apply_homography(CAMERA, np.array([[x_m, y_m]]))[0]
    return float(p[0]), float(p[1])


# ---------------------------------------------------------------- line calls


@pytest.mark.parametrize(
    ("server_half", "side", "inside", "outside"),
    [
        ("near", "deuce", (-2.0, 3.0), (2.0, 3.0)),  # near server, right of the centre -> far-left box
        ("near", "ad", (2.0, 3.0), (-2.0, 3.0)),
        ("far", "deuce", (2.0, -3.0), (-2.0, -3.0)),  # far server faces the camera: his right is -x
        ("far", "ad", (-2.0, -3.0), (2.0, -3.0)),
    ],
)
def test_service_box_is_cross_court(server_half, side, inside, outside):
    box = service_box(server_half, side)
    assert call_ball(inside, box, 0.05).call == "in"
    assert call_ball(outside, box, 0.05).call == "out"


def test_ball_touching_the_line_is_in_and_uncertainty_protects_close_calls():
    edge = SINGLES_HALF_WIDTH_M
    assert call_ball((edge + 0.02, 0.0), SINGLES_COURT, 0.0).call == "in"  # within one ball radius
    assert call_ball((edge + 0.10, 0.0), SINGLES_COURT, 0.0).call == "out"
    c = call_ball((edge + 0.10, 0.0), SINGLES_COURT, 0.30)  # same ball, uncertain position
    assert c.call == "in" and c.close and c.margin_m == pytest.approx(-0.10, abs=1e-3)


# ---------------------------------------------------------------- engine on synthetic points


def make_tracks(invisible=(), no_players=()) -> Tracks:
    f = np.arange(N)
    ball = pd.DataFrame({"frame_idx": f, "t_ms": frame_times_ms(f, FPS), "x": 640.0, "y": 300.0,
                         "visible": ~np.isin(f, list(invisible)), "interpolated": False, "is_bounce": False})
    frame_to_ref = np.linalg.inv(REF_TO_METRES) @ np.linalg.inv(CAMERA)
    kps = [tuple(p) for p in apply_homography(CAMERA, np.array([(x, y) for _, x, y in KEYPOINTS_M]))]
    court = pd.DataFrame([court_row(i, frame_to_ref, kps, 720) for i in f])
    court.insert(1, "t_ms", frame_times_ms(f, FPS))
    rows = []
    for i in f:
        if i in no_players:
            continue
        for half, (cx, cy) in (("near", (1.0, -12.5)), ("far", (-1.0, 12.5))):
            u, v = px(cx, cy)
            rows.append(player_row(int(i), Candidate((u - 20, v - 90, u + 20, v), 0.9, None, cx, cy)))
            assert rows[-1]["court_half"] == half
    return Tracks(ball, court, rows_to_frame(rows, FPS), np.zeros(N, dtype=int), FPS, 720)


def bounce(frame: int, x_m: float, y_m: float, estimated: bool = False) -> Bounce:
    u, v = px(x_m, y_m)
    return Bounce(frame, u, v, (x_m, y_m), estimated)


def point(*shots: tuple[int, str, Bounce | None]) -> PointClip:
    return PointClip([Shot(Hit(f, side), b) for f, side, b in shots], segment_id=0, complete=True)


def run(points: list[PointClip], tracks: Tracks | None = None) -> EventEngine:
    eng = EventEngine(1, tracks or make_tracks(), ScoreKeeper(1))
    eng.process(points)
    return eng


def types(eng: EventEngine) -> list[str]:
    return [e.type.value for e in eng.events]


def test_ace():
    # Near player (player 1) serves from the right (x=+1.0 -> deuce) into the far-left box; no return.
    eng = run([point((10, "near", bounce(25, -2.0, 4.0)))])
    assert types(eng) == ["ace"]
    e = eng.events[0]
    assert e.point_winner == 1 and e.player_id == 1 and e.serve_number == 1 and e.location_m.x == -2.0
    assert eng.keeper.point_display() == ("15", "0")


def test_fault_then_double_fault():
    long_serve = bounce(25, -2.0, 8.0)  # 1.6 m beyond the service line
    eng = run([point((10, "near", long_serve)), point((110, "near", bounce(125, -2.0, 8.0)))])
    assert types(eng) == ["fault", "double_fault"]
    assert eng.events[1].serve_number == 2 and eng.events[1].point_winner == 2
    assert eng.keeper.point_display() == ("0", "15")


def test_rally_winner_and_unforced_error():
    rally_winner = point((10, "near", bounce(25, -2.0, 4.0)), (40, "far", bounce(55, 0.5, -8.0)),
                         (70, "near", bounce(85, 3.0, 9.0)))
    rally_error = point((200, "near", bounce(215, -2.0, 4.0)), (230, "far", bounce(245, 0.0, -13.5)))
    eng = run([rally_winner, rally_error])
    assert types(eng) == ["winner", "unforced_error"]
    assert eng.events[0].point_winner == 1 and eng.events[0].details["opponent_distance_m"] > 2.0
    assert eng.events[1].player_id == 2 and eng.events[1].point_winner == 1 and eng.events[1].call == "out"


def test_close_call_on_estimated_bounce_is_in():
    # Last bounce estimated 15 cm outside the sideline: within its uncertainty, so the ball is IN.
    p = point((10, "near", bounce(25, -2.0, 4.0)), (40, "far", bounce(55, SINGLES_HALF_WIDTH_M + 0.15, -9.0,
                                                                       estimated=True)))
    eng = run([p])
    assert types(eng) == ["winner"]
    d = eng.events[0].details
    assert d["close_call"] and d["bounce_estimated"] and d["margin_m"] < 0 < d["uncertainty_m"] + d["margin_m"]


def test_returned_ball_was_in_even_if_measured_out():
    # The serve's bounce measures out by 20 cm on an estimated position and the receiver returned it.
    p = point((10, "near", bounce(25, -2.0, 6.6, estimated=True)), (40, "far", bounce(55, 0.0, -13.5)))
    assert types(run([p])) == ["unforced_error"]  # no fault: the serve stays in


def test_gatekeeper_rejects_and_logs():
    tracks = make_tracks(invisible=range(0, 100))
    eng = run([point((10, "near", bounce(25, -2.0, 4.0)))], tracks)
    assert types(eng) == [] and eng.rejections[0].failed_checks == ["ball_continuity"]
    assert eng.rejections[0].measurements["ball_visible_ratio"] == 0.0
    assert eng.keeper.point_display() == ("0", "0")  # a rejected event never reaches the score

    tracks = make_tracks(no_players=range(0, 100))
    eng = run([point((10, "near", bounce(25, -2.0, 4.0)))], tracks)
    assert eng.rejections[0].failed_checks == ["player_presence"]

    # Two point-ending events 1 s apart: the second fails the timing check.
    eng = run([point((10, "near", bounce(25, -2.0, 4.0))), point((40, "near", bounce(55, 2.0, 4.0)))])
    assert types(eng) == ["ace"] and eng.rejections[0].failed_checks == ["timing"]


def test_player_ids_follow_change_of_ends():
    eng = EventEngine(1, make_tracks(), ScoreKeeper(1))
    for _ in range(4):
        eng.keeper.point_won_by(1)  # player 1 wins game 1 -> ends change
    eng.process([point((200, "near", bounce(215, -2.0, 4.0)))])
    # Player 2 is now on the near half and serves game 2.
    assert eng.events[0].type == EventType.ACE and eng.events[0].player_id == 2 and eng.events[0].point_winner == 2
