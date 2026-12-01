"""FrameReader (speed fix 1): same frames as iter_frames(), without re-decoding from frame 0 per chunk."""

from pathlib import Path

import cv2
import numpy as np
import pytest

from app.pipeline.video import FrameReader, iter_frames, read_frames

FRAMES = 60


@pytest.fixture(scope="module")
def video(tmp_path_factory) -> Path:
    """A small mp4 whose frames all differ (an inter-frame codec, like real broadcast files)."""
    path = tmp_path_factory.mktemp("video") / "clip.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 25, (64, 48))
    rng = np.random.default_rng(0)
    for i in range(FRAMES):
        frame = rng.integers(0, 40, (48, 64, 3), dtype=np.uint8)
        cv2.putText(frame, str(i), (4, 40), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (255, 255, 255), 2)
        writer.write(frame)
    writer.release()
    return path


def _reference(video: Path, start: int, end: int) -> list[tuple[int, np.ndarray]]:
    return list(iter_frames(video, start, end))


def _same(got, want) -> bool:
    return [i for i, _ in got] == [i for i, _ in want] and all(
        np.array_equal(a, b) for (_, a), (_, b) in zip(got, want, strict=True)
    )


def test_consecutive_chunks_match_iter_frames_and_open_once(video):
    with FrameReader(video) as reader:
        for start in range(0, FRAMES, 16):
            end = min(start + 16, FRAMES)
            assert _same(list(reader.frames(start, end)), _reference(video, start, end))
        assert reader.reopen_count == 1


def test_overlapping_start_is_served_from_recent_frames(video):
    """The ball stage asks for 2 frames before each chunk; that must not reopen the video."""
    with FrameReader(video) as reader:
        list(reader.frames(0, 20))
        got = list(reader.frames(18, 40))
        assert _same(got, _reference(video, 18, 40))
        assert reader.reopen_count == 1


def test_going_back_further_reopens_and_stays_exact(video):
    with FrameReader(video) as reader:
        list(reader.frames(0, 50))
        assert _same(list(reader.frames(5, 15)), _reference(video, 5, 15))
        assert reader.reopen_count == 2


def test_skipping_ahead_and_resuming_mid_video(video):
    """A resumed stage starts at its first unfinished chunk."""
    with FrameReader(video) as reader:
        assert _same(list(reader.frames(30, 45)), _reference(video, 30, 45))
        assert _same(list(reader.frames(45, FRAMES)), _reference(video, 45, FRAMES))
        assert reader.reopen_count == 1


def test_end_past_the_video_stops_quietly(video):
    with FrameReader(video) as reader:
        got = list(reader.frames(FRAMES - 5, FRAMES + 20))
    assert [i for i, _ in got] == list(range(FRAMES - 5, FRAMES))


def test_caller_stopping_early_keeps_the_reader_consistent(video):
    with FrameReader(video) as reader:
        for idx, _ in reader.frames(0, 30):
            if idx == 9:
                break
        assert _same(list(reader.frames(10, 25)), _reference(video, 10, 25))
        assert reader.reopen_count == 1


def test_read_frames_without_a_reader_is_iter_frames(video):
    assert _same(list(read_frames(video, 3, 9)), _reference(video, 3, 9))


def test_close_is_idempotent(video):
    reader = FrameReader(video)
    list(reader.frames(0, 3))
    reader.close()
    reader.close()
    assert _same(list(reader.frames(0, 3)), _reference(video, 0, 3))  # reopens after close
