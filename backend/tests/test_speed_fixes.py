"""Speed fix 2 (court on key frames) and the ball stage reading through the shared FrameReader.

The real models need torch (only in .venv-vision), so they are replaced by small stand-ins here.
(Speed fix 3, batching the ball model, was removed after it measured slower on Colab.)
"""

from pathlib import Path

import cv2
import numpy as np
import pytest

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


# ---------------------------------------------------------------- ball: one frame per model call


class _FakeBallDetector:
    def postprocess(self, heatmap, prev_pred, scale=1, max_dist=40):
        return float(heatmap.mean()), 1.0


def test_ball_chunks_share_one_open_video_and_run_one_frame_per_call(video):
    calls: list[int] = []
    tracker = BallTracker.__new__(BallTracker)
    tracker.detector = _FakeBallDetector()

    def infer(window):
        calls.append(len(window))
        return np.full((1, 360, 640), 10, dtype=np.int64)

    tracker._infer = infer
    seg = np.zeros(FRAMES, int)
    with FrameReader(video) as reader:
        first = tracker.detect_chunk(video, 25.0, seg, 0, 20, None, reader)
        second = tracker.detect_chunk(video, 25.0, seg, 20, FRAMES, first, reader)  # starts 2 frames early
        assert reader.reopen_count == 1
    assert len(calls) == FRAMES - 2 and set(calls) == {3}  # one 3-frame window per call
    assert first.frame_idx.tolist() == list(range(20)) and second.frame_idx.tolist() == list(range(20, FRAMES))
    assert not first.visible[:2].any() and second.visible.all()


# ---------------------------------------------------------------- ball: half precision on a GPU (speed fix 4)


class _FakeTorch:
    """Just enough of torch for BallTracker._infer; records whether autocast was used."""

    float16 = "float16"

    def __init__(self):
        self.autocast_calls: list[tuple] = []

    def inference_mode(self):
        from contextlib import nullcontext

        return nullcontext()

    def autocast(self, device_type, dtype):
        from contextlib import nullcontext

        self.autocast_calls.append((device_type, dtype))
        return nullcontext()

    def from_numpy(self, arr):
        class _T:
            def to(self, device):
                return arr

        return _T()


class _FakeOut:
    def __init__(self, arr):
        self.arr = arr

    def argmax(self, dim):
        return _FakeOut(self.arr.argmax(axis=dim))

    def cpu(self):
        return self

    def numpy(self):
        return self.arr


class _FakeModelDetector:
    def model(self, inp):
        return _FakeOut(np.zeros((1, 4, 360, 640), dtype=np.float32))


def _tracker_with(device: str) -> tuple[BallTracker, _FakeTorch]:
    from app.pipeline.ball import use_half_precision

    tracker = BallTracker.__new__(BallTracker)
    tracker._torch = _FakeTorch()
    tracker.device = device
    tracker.detector = _FakeModelDetector()
    tracker.half = use_half_precision(device)
    return tracker, tracker._torch


def test_half_precision_only_on_cuda():
    from app.pipeline.ball import use_half_precision

    assert use_half_precision("cuda") and use_half_precision("cuda:0")
    assert not use_half_precision("cpu")


def test_half_precision_can_be_switched_off(monkeypatch):
    from app.pipeline import ball

    monkeypatch.setattr(ball, "BALL_HALF_PRECISION", False)
    assert not ball.use_half_precision("cuda")


@pytest.mark.parametrize(("device", "autocast_used"), [("cuda", True), ("cpu", False)])
def test_infer_uses_autocast_only_in_half_precision(device, autocast_used):
    from collections import deque

    tracker, torch = _tracker_with(device)
    window = deque([np.zeros((360, 640, 3), np.uint8)] * 3, maxlen=3)
    heatmap = tracker._infer(window)
    assert heatmap.shape == (1, 360, 640)
    assert torch.autocast_calls == ([("cuda", "float16")] if autocast_used else [])
