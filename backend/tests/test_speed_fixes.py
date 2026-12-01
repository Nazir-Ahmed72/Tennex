"""Speed fixes 2 (court on key frames) and 3 (batched ball model): same logic, fewer model calls.

The real models need torch (only in .venv-vision), so they are replaced by small stand-ins here.
"""

from pathlib import Path

import cv2
import numpy as np
import pandas as pd
import pytest

from app.pipeline import ball as ball_mod
from app.pipeline.ball import BallTracker
from app.pipeline.court import CourtDetector, court_keyframes, nearest_keyframes
from app.pipeline.video import FrameReader

FRAMES = 40


@pytest.fixture(scope="module")
def video(tmp_path_factory) -> Path:
    path = tmp_path_factory.mktemp("video") / "clip.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 25, (64, 48))
    for i in range(FRAMES):
        writer.write(np.full((48, 64, 3), i * 5, dtype=np.uint8))
    writer.release()
    return path


# ---------------------------------------------------------------- court key frames


def test_keyframes_every_stride_plus_shot_and_chunk_starts():
    seg = np.array([0] * 13 + [1] * 17)
    key = court_keyframes(seg, 3, 30, 5)
    frames = np.arange(3, 30)[key].tolist()
    assert frames == [3, 5, 10, 13, 15, 20, 25]  # chunk start 3, multiples of 5, shot start 13


def test_nearest_keyframe_stays_in_its_shot_and_prefers_earlier_on_ties():
    seg = np.array([0] * 8 + [1] * 8)
    key = np.zeros(16, bool)
    key[[0, 4, 8, 14]] = True
    src = nearest_keyframes(seg, 0, 16, key).tolist()
    # frame 2 is a tie between 0 and 4 -> 0; frames 5-7 belong to shot 0 -> 4, never 8
    assert src[:8] == [0, 0, 0, 4, 4, 4, 4, 4]
    assert src[8:] == [8, 8, 8, 8, 14, 14, 14, 14]


def test_nearest_keyframe_with_an_offset_chunk():
    seg = np.zeros(30, int)
    key = court_keyframes(seg, 20, 30, 10)
    assert nearest_keyframes(seg, 20, 30, key).tolist() == [20] * 10


class _CountingCourt(CourtDetector):
    """CourtDetector with the network replaced: records which frames were detected."""

    def __init__(self):
        self.calls: list[int] = []

    def detect(self, frame):
        self.calls.append(int(frame[0, 0, 0]))
        return None, []


def test_court_chunk_detects_key_frames_only_and_fills_every_frame(video):
    seg = np.array([0] * 22 + [1] * 18)
    det = _CountingCourt()
    with FrameReader(video) as reader:
        df = det.detect_chunk(video, 25.0, 10, 40, reader, seg, stride=10)
    assert df["frame_idx"].tolist() == list(range(10, 40))
    assert len(det.calls) == 4  # frames 10, 20, 22 (new shot), 30
    assert df["t_ms"].tolist() == [round(f * 40) for f in range(10, 40)]


def test_court_chunk_without_segments_detects_every_frame(video):
    det = _CountingCourt()
    df = det.detect_chunk(video, 25.0, 0, 12)
    assert len(det.calls) == 12 and df["frame_idx"].tolist() == list(range(12))


# ---------------------------------------------------------------- ball batches


class _FakeBallDetector:
    """postprocess depends on prev_pred, so a wrong order or a missed reset changes the output."""

    def postprocess(self, heatmap, prev_pred, scale=1, max_dist=40):
        level = float(heatmap.mean())
        x = level + (prev_pred[0] or 0.0) * 0.5
        return x, level


def _fake_tracker(batch: int, calls: list[int]) -> BallTracker:
    tracker = BallTracker.__new__(BallTracker)
    tracker.device = "cuda" if batch > 1 else "cpu"
    tracker.detector = _FakeBallDetector()

    def infer(inputs):
        calls.append(len(inputs))
        return np.stack([np.full((360, 640), inp[0, 0, 0] * 255, dtype=np.float32) for inp in inputs])

    tracker._infer = infer
    return tracker


def _run_ball(video, batch, seg, previous=None, monkeypatch=None):
    monkeypatch.setattr(ball_mod, "BALL_BATCH_SIZE_GPU", batch)
    calls: list[int] = []
    tracker = _fake_tracker(batch, calls)
    with FrameReader(video) as reader:
        df = tracker.detect_chunk(video, 25.0, seg, 5, 40, previous, reader)
    return df, calls


def test_batched_ball_gives_the_same_track_as_one_frame_at_a_time(video, monkeypatch):
    seg = np.array([0] * 18 + [1] * 22)  # a camera cut at frame 18
    previous = pd.DataFrame({"frame_idx": [4], "x": [100.0], "y": [50.0], "visible": [True]})
    one, calls_one = _run_ball(video, 1, seg, previous, monkeypatch)
    many, calls_many = _run_ball(video, 8, seg, previous, monkeypatch)
    pd.testing.assert_frame_equal(one, many)
    assert set(calls_one) == {1} and max(calls_many) == 8
    assert sum(calls_one) == sum(calls_many) == 35 - 2  # no detection on the 2 frames after the cut
    assert not one.loc[one.frame_idx.isin([18, 19]), "visible"].any()
