"""[CHANGE gap-bounce+hits 2026-10-17] NEW FILE. Jump filter, hit cleaning and R5 (bounce from the
ball's path across a detection gap)."""

import numpy as np
import pandas as pd

from app.pipeline.ball import remove_jumps
from app.pipeline.bounce_rules import Hit, clean_hits, path_bounces
from app.pipeline.video import frame_times_ms

FPS = 30.0


def _ball(xs, ys):
    n = len(xs)
    f = np.arange(n)
    x = np.array(xs, dtype=float)
    return pd.DataFrame({
        "frame_idx": f, "t_ms": frame_times_ms(f, FPS), "x": x, "y": np.array(ys, dtype=float),
        "visible": ~np.isnan(x), "interpolated": False, "confidence": np.where(np.isnan(x), np.nan, 0.9),
        "vx": np.nan, "vy": np.nan, "speed": np.nan, "is_bounce": False, "bounce_prob": np.nan,
    })  # fmt: skip


def test_jump_filter_drops_single_and_paired_wrong_objects():
    n = 20
    xs = [100.0 + 10 * i for i in range(n)]
    ys = [300.0 + 8 * i for i in range(n)]
    xs[6], ys[6] = 900.0, 100.0  # one wrong detection
    xs[12], ys[12], xs[13], ys[13] = 600.0, 50.0, 601.0, 52.0  # two in a row (like frames 1619-1620)
    out = remove_jumps(_ball(xs, ys), np.zeros(n, dtype=int))
    assert out.loc[~out["visible"], "frame_idx"].tolist() == [6, 12, 13]
    assert out["x"].isna().sum() == 3


def test_jump_filter_keeps_a_sharp_bounce_or_hit():
    # Fast ball that turns around (40 px/frame) - real motion must stay.
    ys = [200.0 + 40 * i for i in range(8)] + [480.0 - 40 * i for i in range(1, 9)]
    xs = [500.0 + 5 * i for i in range(16)]
    out = remove_jumps(_ball(xs, ys), np.zeros(16, dtype=int))
    assert out["visible"].all()


def _court(n, net_y=300.0):
    return pd.DataFrame({"frame_idx": np.arange(n), "net_y1": net_y, "net_y2": net_y})


def test_clean_hits_same_player_twice_keeps_the_real_one():
    # Far hit at 5 (ball turns but hardly moves), real far hit at 15 (ball then flies down the screen).
    wobble = [90.0, 95.0, 92.0, 96.0, 94.0, 95.0, 93.0, 94.0, 92.0, 91.0]
    ys = [100.0] * 5 + wobble + [90.0 + 25 * i for i in range(1, 16)]
    ball = _ball([500.0] * len(ys), ys)
    kept, removed = clean_hits([Hit(5, "far"), Hit(15, "far")], ball, _court(len(ys)), np.zeros(len(ys), int), FPS)
    assert kept == [Hit(15, "far")] and removed == [Hit(5, "far")]


def test_clean_hits_needs_the_ball_to_cross_the_net():
    # Far hit, ball falls into the net (never below the net line at y=300), then a "near hit" at 20.
    ys = [100.0 + 10 * i for i in range(20)] + [295.0] * 5
    ball = _ball([500.0] * len(ys), [min(v, 295.0) for v in ys])
    kept, removed = clean_hits([Hit(0, "far"), Hit(22, "near")], ball, _court(len(ys)), np.zeros(len(ys), int), FPS)
    assert kept == [Hit(0, "far")] and removed == [Hit(22, "near")]
    # The same ball going past the net line counts.
    ball2 = _ball([500.0] * 25, [100.0 + 15 * i for i in range(25)])
    kept2, _ = clean_hits([Hit(0, "far"), Hit(22, "near")], ball2, _court(25), np.zeros(25, int), FPS)
    assert kept2 == [Hit(0, "far"), Hit(22, "near")]


def test_path_bounce_is_found_inside_a_detection_gap():
    # Ball comes down (y +20/frame) to a bounce at frame 10, then goes up (y -15/frame); 8..12 not detected.
    ys = [300.0 + 20 * i for i in range(11)] + [500.0 - 15 * i for i in range(1, 10)]
    xs = [400.0 + 6 * i for i in range(20)]
    for i in range(8, 13):
        xs[i] = np.nan
    cands = path_bounces(_ball(xs, ys), 0, 19, 720)
    assert cands and cands[0][1] == 10
    assert abs(cands[0][3] - 500.0) < 15  # estimated y of the bounce


def test_path_bounce_needs_enough_points():
    xs = [np.nan] * 8 + [400.0, 410.0] + [np.nan] * 5 + [450.0, 455.0, 460.0]
    ys = [np.nan] * 8 + [300.0, 320.0] + [np.nan] * 5 + [330.0, 320.0, 310.0]
    assert path_bounces(_ball(xs, ys), 0, 17, 720) == []
