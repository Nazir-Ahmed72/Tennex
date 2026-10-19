"""Vision stack (Modules 1-4) logic, tested without the models: geometry, track post-processing,
player selection and the resumable chunk runner."""

from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from app.contracts.court import HALF_LENGTH_M, KEYPOINTS_M, NET_POST_X_M
from app.contracts.manifest import RunManifest, StageName, StageStatus, VideoInfo, load_manifest, save_manifest
from app.contracts.tracks import read_track, validate_track
from app.pipeline.ball import compute_velocity, interpolate_gaps
from app.pipeline.court import court_row, homography_from_row
from app.pipeline.geometry import (
    REF_KEYPOINTS_PX,
    REF_TO_METRES,
    apply_homography,
    metres_to_pixel_matrix,
    pixel_to_metres_matrix,
)
from app.pipeline.ingestion import build_frames_track
from app.pipeline.players import Candidate, Previous, in_play_area, player_row, rows_to_frame, select_players
from app.pipeline.stages import run_chunked_stage
from app.pipeline.video import frame_times_ms
from app.storage import chunk_path, manifest_path, track_path

FPS = 30.0
KP_M = np.array([(x, y) for _, x, y in KEYPOINTS_M])

# A plausible broadcast camera: court metres -> pixels of a 1280x720 frame.
CAMERA = np.array([[60.0, -8.0, 640.0], [0.0, -14.0, 420.0], [0.0, -0.012, 1.0]])


# ---------------------------------------------------------------- geometry


def test_reference_court_maps_to_contract_keypoints():
    mapped = apply_homography(REF_TO_METRES, np.array(REF_KEYPOINTS_PX, dtype=float))
    assert np.abs(mapped - KP_M).max() < 0.02  # within 2 cm


def test_reference_keypoints_match_tennis_project_clone():
    pytest.importorskip("matplotlib")
    from app.pipeline.third_party import TENNIS_PROJECT_DIR, use_tennis_project

    if not TENNIS_PROJECT_DIR.is_dir():
        pytest.skip("third_party/TennisProject not cloned")
    use_tennis_project()
    from court_reference import CourtReference

    assert [tuple(p) for p in CourtReference().key_points] == [tuple(p) for p in REF_KEYPOINTS_PX]


def _frame_to_ref(camera: np.ndarray) -> np.ndarray:
    """The frame -> reference-court homography TennisCourtDetector would return for this camera."""
    return np.linalg.inv(REF_TO_METRES) @ np.linalg.inv(camera)


def test_pixel_to_metres_matrix_inverts_camera():
    to_m = pixel_to_metres_matrix(_frame_to_ref(CAMERA))
    pixels = apply_homography(CAMERA, KP_M)
    assert np.allclose(apply_homography(to_m, pixels), KP_M, atol=1e-6)
    assert np.allclose(metres_to_pixel_matrix(to_m), CAMERA / CAMERA[2, 2], atol=1e-6)


# ---------------------------------------------------------------- court rows


def test_court_row_projects_keypoints_and_net():
    pixels = apply_homography(CAMERA, KP_M)
    row = court_row(5, _frame_to_ref(CAMERA), [tuple(p) for p in pixels], frame_height=720)
    assert row["valid"] and row["reproj_error_px"] < 1e-6
    assert row["kp13_x"] == pytest.approx(pixels[13, 0]) and row["kp13_y"] == pytest.approx(pixels[13, 1])
    net = apply_homography(CAMERA, np.array([(-NET_POST_X_M, 0.0), (NET_POST_X_M, 0.0)]))
    assert (row["net_x1"], row["net_y2"]) == pytest.approx((net[0, 0], net[1, 1]))
    h = homography_from_row(pd.Series(row))
    assert np.allclose(apply_homography(h, pixels), KP_M, atol=1e-6)


def test_court_row_invalid_when_keypoints_disagree_or_missing():
    pixels = apply_homography(CAMERA, KP_M) + 40.0  # detections far from the fitted court
    row = court_row(0, _frame_to_ref(CAMERA), [tuple(p) for p in pixels], frame_height=720)
    assert not row["valid"] and row["reproj_error_px"] > 15
    empty = court_row(0, None, [None] * 14, frame_height=720)
    assert not empty["valid"] and np.isnan(empty["h00"])
    assert homography_from_row(pd.Series(empty)) is None


def test_court_rows_follow_contract():
    pixels = [tuple(p) for p in apply_homography(CAMERA, KP_M)]
    df = pd.DataFrame([court_row(0, _frame_to_ref(CAMERA), pixels, 720), court_row(1, None, [None] * 14, 720)])
    df.insert(1, "t_ms", frame_times_ms(df["frame_idx"].to_numpy(), FPS))
    validate_track(df, "court")


# ---------------------------------------------------------------- frames


def test_frames_track_segments_and_cuts():
    df = build_frames_track(6, FPS, cuts=[2, 4, 99])
    assert df["segment_id"].tolist() == [0, 0, 1, 1, 2, 2]
    assert df["is_cut"].tolist() == [False, False, True, False, True, False]
    assert df["t_ms"].tolist() == [0, 33, 67, 100, 133, 167]
    validate_track(df, "frames")


# ---------------------------------------------------------------- ball post-processing


def _ball(x):
    x = np.array(x, dtype=float)
    n = len(x)
    idx = np.arange(n)
    return pd.DataFrame({
        "frame_idx": idx, "t_ms": frame_times_ms(idx, FPS), "x": x, "y": x * 0.5,
        "visible": ~np.isnan(x), "interpolated": False, "confidence": np.where(np.isnan(x), np.nan, 0.9),
        "vx": np.nan, "vy": np.nan, "speed": np.nan, "is_bounce": False, "bounce_prob": np.nan,
    })  # fmt: skip


def test_interpolate_fills_short_gaps_within_a_shot():
    nan = np.nan
    df = _ball([0, nan, nan, 30, nan, nan, nan, nan, nan, 90, 100, nan, 120])
    seg = np.array([0] * 11 + [1] * 2)
    out = interpolate_gaps(df, seg, max_gap=4)
    assert out["x"].tolist()[:4] == pytest.approx([0, 10, 20, 30])
    assert out["interpolated"].tolist()[:4] == [False, True, True, False]
    assert out["x"].iloc[4:9].isna().all()  # gap of 5 > max_gap
    assert np.isnan(out["x"].iloc[11])  # gap crosses a camera cut
    assert not out["visible"].iloc[1]  # interpolated frames are still "not detected"
    validate_track(out, "ball")


def test_velocity_in_pixels_per_second():
    nan = np.nan
    df = _ball([0, 10, 20, nan, 50])
    out = compute_velocity(df, np.zeros(5, dtype=int))
    assert out["vx"].iloc[1] == pytest.approx(10 * FPS, rel=0.02)
    assert out["vx"].iloc[0] == pytest.approx(10 * FPS, rel=0.02)  # one-sided at the start
    assert np.isnan(out["vx"].iloc[3]) and np.isnan(out["vx"].iloc[4])  # no neighbour
    assert out["speed"].iloc[1] == pytest.approx(np.hypot(out["vx"].iloc[1], out["vy"].iloc[1]))


# ---------------------------------------------------------------- players


def _cand(x, y, tid=None, conf=0.9):
    return Candidate((0.0, 0.0, 10.0, 30.0), conf, tid, x, y)


def test_play_area_drops_spectators():
    assert in_play_area(0.0, -HALF_LENGTH_M - 3)  # behind the baseline
    assert not in_play_area(9.0, 0.0)  # in the stands
    assert not in_play_area(0.0, 20.0)


def test_select_prefers_baseline_player_over_ball_kid():
    ball_kid = _cand(6.0, -0.5)
    player = _cand(1.0, -12.0)
    far = _cand(-2.0, 11.0)
    chosen = select_players([ball_kid, player, far], 0, {})
    assert chosen["near"] is player and chosen["far"] is far


def test_select_keeps_following_the_same_player():
    at_net = _cand(0.5, -3.0, tid=7)  # the player came to the net
    other = _cand(0.0, -11.5, tid=9)  # someone else near the baseline
    prev = {"near": Previous(10, _cand(0.6, -3.2, tid=7))}
    assert select_players([other, at_net], 11, prev)["near"] is at_net
    # Without tracker ids, the nearest one to the last position wins.
    prev = {"near": Previous(10, _cand(0.6, -3.2))}
    assert select_players([_cand(0, -11.5), _cand(0.5, -3.0)], 11, prev)["near"].court_y == -3.0
    # A stale previous position is ignored.
    assert select_players([_cand(0, -11.5), _cand(0.5, -3.0)], 40, prev)["near"].court_y == -11.5


def test_player_rows_follow_contract():
    rows = [player_row(3, _cand(0.0, -12.0, tid=1)), player_row(3, _cand(0.0, 12.0)), player_row(4, _cand(1, 11))]
    df = validate_track(rows_to_frame(rows, FPS), "players")
    assert df["player_id"].tolist() == [1, 2, 2]
    assert df["court_half"].tolist() == ["near", "far", "far"]


# ---------------------------------------------------------------- chunk runner


def _setup_manifest(settings, match_id=1, frames=250) -> Path:
    path = manifest_path(settings.data_dir, match_id, create_dir=True)
    video = VideoInfo(path="raw/1/v.mp4", fps=FPS, frame_count=frames, width=1280, height=720)
    save_manifest(RunManifest(match_id=match_id, video=video), path)
    return path


def _fake_ball(start, end, previous):
    df = _ball(np.arange(start, end, dtype=float))
    df["frame_idx"] = np.arange(start, end)
    df["t_ms"] = frame_times_ms(df["frame_idx"].to_numpy(), FPS)
    return df


def test_chunked_stage_resumes_after_failure(tmp_settings):
    m_path = _setup_manifest(tmp_settings)
    calls = []

    def flaky(start, end, previous):
        calls.append(start)
        if start == 200 and calls.count(200) == 1:
            raise RuntimeError("Colab disconnected")
        if start > 0:
            assert previous is not None and previous["frame_idx"].iloc[-1] == start - 1
        return _fake_ball(start, end, previous)

    with pytest.raises(RuntimeError):
        run_chunked_stage(tmp_settings, 1, StageName.BALL, flaky, chunk_size=100)
    st = load_manifest(m_path).stages[StageName.BALL]
    assert st.status == StageStatus.FAILED and st.completed_chunks == [0, 1] and "Colab" in st.error

    out = run_chunked_stage(tmp_settings, 1, StageName.BALL, flaky, chunk_size=100)
    assert calls == [0, 100, 200, 200]  # finished chunks were not redone
    st = load_manifest(m_path).stages[StageName.BALL]
    assert st.status == StageStatus.DONE and st.progress == 1.0 and st.output == "ball.parquet"
    df = read_track(out, "ball")
    assert df["frame_idx"].tolist() == list(range(250))
    assert chunk_path(tmp_settings.data_dir, 1, "ball", 2).exists()

    # A finished stage is skipped; force redoes it.
    run_chunked_stage(tmp_settings, 1, StageName.BALL, flaky, chunk_size=100)
    assert len(calls) == 4
    run_chunked_stage(tmp_settings, 1, StageName.BALL, flaky, chunk_size=100, force=True)
    assert len(calls) == 7


def test_chunked_stage_restarts_when_chunk_size_changes(tmp_settings):
    _setup_manifest(tmp_settings, frames=120)
    calls = []

    def process(start, end, previous):
        calls.append((start, end))
        return _fake_ball(start, end, previous)

    run_chunked_stage(tmp_settings, 1, StageName.BALL, process, chunk_size=100)
    run_chunked_stage(tmp_settings, 1, StageName.BALL, process, chunk_size=60, force=True)
    assert calls == [(0, 100), (100, 120), (0, 60), (60, 120)]
    assert len(read_track(track_path(tmp_settings.data_dir, 1, "ball"), "ball")) == 120


def test_finalize_runs_on_merged_track(tmp_settings):
    _setup_manifest(tmp_settings, frames=150)

    def finalize(df):
        assert len(df) == 150
        df = df.copy()
        df.loc[10, "is_bounce"] = True
        return df

    out = run_chunked_stage(tmp_settings, 1, StageName.BALL, _fake_ball, chunk_size=100, finalize=finalize)
    assert read_track(out, "ball")["is_bounce"].sum() == 1
