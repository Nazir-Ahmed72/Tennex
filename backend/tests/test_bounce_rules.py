"""[CHANGE bounce-rules 2026-10-16] NEW FILE. Racket-hit detection and the bounce rules R1-R4,
tested on a synthetic rally seen through a known camera."""

import json

import numpy as np
import pandas as pd

from app.contracts.manifest import RunManifest, VideoInfo, save_manifest
from app.contracts.tracks import read_track, write_track
from app.pipeline.bounce_rules import detect_hits, near_court, refine_bounces, refine_match, undo_match
from app.pipeline.court import court_row
from app.pipeline.geometry import REF_TO_METRES, apply_homography
from app.pipeline.ingestion import build_frames_track
from app.pipeline.players import Candidate, player_row, rows_to_frame
from app.pipeline.video import frame_times_ms
from app.storage import manifest_path, track_path

FPS = 30.0
N = 100
# Court metres -> pixels of a 1280x720 frame (near baseline at y~513 px, far baseline at y~296 px).
CAMERA = np.array([[60.0, -8.0, 640.0], [0.0, -14.0, 420.0], [0.0, -0.012, 1.0]])
# Ball image height at key frames: far hit (10), near bounce (28), near hit (40), far bounce (55), far hit (68).
# The near bounce is the ball's lowest point on screen, like the real case in match 3 (frame 403).
KEYS = {0: 300, 10: 220, 28: 485, 34: 465, 40: 475, 48: 250, 55: 341, 60: 300, 68: 225, 99: 400}


def _court(invalid=()):
    frame_to_ref = np.linalg.inv(REF_TO_METRES) @ np.linalg.inv(CAMERA)
    from app.contracts.court import KEYPOINTS_M

    pixels = [tuple(p) for p in apply_homography(CAMERA, np.array([(x, y) for _, x, y in KEYPOINTS_M]))]
    rows = [court_row(f, None if f in invalid else frame_to_ref, pixels, 720) for f in range(N)]
    df = pd.DataFrame(rows)
    df.insert(1, "t_ms", frame_times_ms(df["frame_idx"].to_numpy(), FPS))
    return df


def _players():
    near = Candidate((610.0, 420.0, 670.0, 540.0), 0.9, 1, 0.0, -13.0)
    far = Candidate((625.0, 230.0, 655.0, 285.0), 0.9, 2, 0.0, 13.0)
    return rows_to_frame([player_row(f, c) for f in range(N) for c in (near, far)], FPS)


def _ball(flags=(), probs=None):
    f = np.arange(N)
    y = np.interp(f, list(KEYS), list(KEYS.values()))
    prob = np.zeros(N)
    for k, v in (probs or {}).items():
        prob[k] = v
    return pd.DataFrame({
        "frame_idx": f, "t_ms": frame_times_ms(f, FPS), "x": 640.0, "y": y, "visible": True,
        "interpolated": False, "confidence": 0.9, "vx": np.nan, "vy": np.nan, "speed": np.nan,
        "is_bounce": np.isin(f, list(flags)), "bounce_prob": prob,
    })  # fmt: skip


SEGMENTS = np.zeros(N, dtype=int)


def test_hits_are_found_and_a_near_bounce_is_not_taken_for_a_hit():
    hits = detect_hits(_ball(), _players(), SEGMENTS, FPS, 720)
    assert [h.side for h in hits] == ["far", "near", "far"]
    # Smoothing may shift a hit by a frame or two; the near bounce at 28 must not be one of them.
    assert np.allclose([h.frame_idx for h in hits], [10, 40, 68], atol=2)


def test_rules_remove_false_bounces_and_add_a_missing_one():
    ball = _ball(flags=[42, 55, 58, 95], probs={28: 0.3, 42: 0.9, 55: 0.9, 58: 0.5, 95: 0.8})
    refined, report = refine_bounces(ball, _court(invalid={95}), _players(), SEGMENTS, FPS, 720)
    assert report.removed_outside == [95]  # R1: no court in that frame
    assert report.removed_after_hit == [42]  # R2: 2 frames after the near hit at 40
    assert report.removed_duplicate == [58]  # R3: 55 scores higher between the hits at 40 and 68
    assert report.added == [28]  # R4: no bounce between the far hit at 10 and the near hit at 40
    assert report.final == [28, 55]
    assert refined.loc[refined["is_bounce"], "frame_idx"].tolist() == [28, 55]
    assert refined["bounce_prob"].equals(ball["bounce_prob"])  # only is_bounce changes


def test_gap_fill_needs_the_right_half_and_a_minimum_score():
    weak = _ball(flags=[55], probs={28: 0.1, 55: 0.9})  # below GAP_FILL_MIN_PROB
    assert refine_bounces(weak, _court(), _players(), SEGMENTS, FPS, 720)[1].added == []
    wrong_half = _ball(flags=[55], probs={14: 0.6, 55: 0.9})  # 14 is in the air on the far half
    assert refine_bounces(wrong_half, _court(), _players(), SEGMENTS, FPS, 720)[1].added == []


def test_near_court_limits():
    assert near_court((0.0, 12.5)) and near_court((6.5, 0.0))
    assert not near_court((0.0, 13.2)) and not near_court((7.2, 0.0)) and not near_court(None)


def test_rules_do_not_pair_hits_across_a_camera_cut():
    # Cut between the near hit (40) and the far hit (68): the far bounce at 55 is no longer
    # "between two hits", so R3 must not remove the lower-scoring 58.
    segments = np.where(np.arange(N) < 50, 0, 1)
    ball = _ball(flags=[55, 58], probs={55: 0.9, 58: 0.5})
    report = refine_bounces(ball, _court(), _players(), segments, FPS, 720)[1]
    assert report.removed_duplicate == []


def test_refine_match_keeps_the_model_output_and_can_undo(tmp_settings):
    d = tmp_settings.data_dir
    video = VideoInfo(path="raw/1/v.mp4", fps=FPS, frame_count=N, width=1280, height=720)
    save_manifest(RunManifest(match_id=1, video=video), manifest_path(d, 1, create_dir=True))
    model_ball = _ball(flags=[42, 55], probs={28: 0.3, 42: 0.9, 55: 0.9})
    write_track(model_ball, track_path(d, 1, "ball"), "ball")
    write_track(_court(), track_path(d, 1, "court"), "court")
    write_track(_players(), track_path(d, 1, "players"), "players")
    write_track(build_frames_track(N, FPS, []), track_path(d, 1, "frames"), "frames")

    report = refine_match(tmp_settings, 1)
    assert report.final == [28, 55]
    ball_path = track_path(d, 1, "ball")
    assert read_track(ball_path, "ball").loc[lambda b: b["is_bounce"], "frame_idx"].tolist() == [28, 55]
    backup = ball_path.with_name("ball_model.parquet")
    assert read_track(backup, "ball")["is_bounce"].sum() == 2  # the model's version is untouched
    assert json.loads(ball_path.with_name("bounce_report.json").read_text())["added"] == [28]

    # Running again starts from the model's version, not from the refined one.
    assert refine_match(tmp_settings, 1).final == [28, 55]

    assert undo_match(tmp_settings, 1)
    assert read_track(ball_path, "ball").loc[lambda b: b["is_bounce"], "frame_idx"].tolist() == [42, 55]
