"""Reading video files: metadata, frame timestamps and frame ranges.

Frames are always streamed, never all loaded at once: a 2-hour 720p match is
far larger than memory.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np

from app.contracts.manifest import VideoInfo

# FrameReader keeps this many of the latest frames, so the next chunk can start a little earlier
# than where the previous one ended (the ball stage starts 2 frames early) without reopening the video.
KEEP_RECENT_FRAMES = 8


def open_video(path: Path) -> cv2.VideoCapture:
    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise OSError(f"Cannot open video: {path}")
    return cap


def probe_video(path: Path, rel_path: str) -> VideoInfo:
    """Read fps and size from the header, and count frames by decoding.

    CAP_PROP_FRAME_COUNT is only an estimate for many files, and every module
    relies on frame_idx being exact, so the frames are counted for real.
    """
    cap = open_video(path)
    try:
        fps = cap.get(cv2.CAP_PROP_FPS) or 0.0
        width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
        height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
        frame_count = 0
        while cap.grab():
            frame_count += 1
    finally:
        cap.release()
    if fps <= 0:
        raise ValueError(f"Video has no frame rate in its header: {path}")
    return VideoInfo(path=rel_path, fps=fps, frame_count=frame_count, width=width, height=height)


def frame_times_ms(frame_idx: np.ndarray, fps: float) -> np.ndarray:
    """t_ms for each frame index (constant frame rate)."""
    return np.round(np.asarray(frame_idx) * 1000.0 / fps).astype(np.int64)


def iter_frames(path: Path, start: int, end: int) -> Iterator[tuple[int, np.ndarray]]:
    """Yield (frame_idx, BGR frame) for frames in [start, end).

    Frames before `start` are skipped with grab(), which is exact; seeking with
    CAP_PROP_POS_FRAMES can land on the wrong frame for some codecs.
    """
    cap = open_video(path)
    try:
        for _ in range(start):
            if not cap.grab():
                return
        for idx in range(start, end):
            ok, frame = cap.read()
            if not ok:
                return
            yield idx, frame
    finally:
        cap.release()


class FrameReader:
    """Reads one video front to back across many chunk calls (speed fix 1, 2026-12-01).

    Why: iter_frames() opens the video and decodes every frame before `start`, so chunk k of a
    stage decodes k * chunk_size frames before doing any work. That grows with the square of the
    match length (about 79 extra hours per stage for a 2-hour match at 50 fps). A FrameReader
    keeps the video open and remembers where it is, so consecutive chunks continue where the
    last one stopped. It still decodes every frame in order, so the frames are exactly the ones
    iter_frames() gives. It only reopens the video when asked for frames it has already passed
    (e.g. when a stage is re-run), and then skips ahead once.

    Frames handed out may be handed out again (the most recent KEEP_RECENT_FRAMES), so callers
    must not modify them in place.
    """

    def __init__(self, path: Path, keep_recent: int = KEEP_RECENT_FRAMES):
        self.path = path
        self._cap: cv2.VideoCapture | None = None
        self._next = 0  # index of the frame the open capture returns next
        self._recent: deque[tuple[int, np.ndarray]] = deque(maxlen=keep_recent)
        self.reopen_count = 0  # how often the video was (re)opened; for tests and logs

    def frames(self, start: int, end: int) -> Iterator[tuple[int, np.ndarray]]:
        """Yield (frame_idx, BGR frame) for frames in [start, end), like iter_frames()."""
        if self._cap is None or start < self._next - len(self._recent):
            self._open()
        for idx, frame in list(self._recent):  # the overlap with the previous call, if any
            if start <= idx < end:
                yield idx, frame
        while self._next < start:  # only after a reopen, or when chunks are skipped
            if not self._cap.grab():
                return
            self._next += 1
        while self._next < end:
            ok, frame = self._cap.read()
            if not ok:
                return
            # Count the frame before handing it out: a caller that stops early leaves us consistent.
            idx = self._next
            self._next += 1
            self._recent.append((idx, frame))
            yield idx, frame

    def close(self) -> None:
        if self._cap is not None:
            self._cap.release()
            self._cap = None

    def _open(self) -> None:
        self.close()
        self._cap = open_video(self.path)
        self._next = 0
        self._recent.clear()
        self.reopen_count += 1

    def __enter__(self) -> FrameReader:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


def read_frames(
    path: Path, start: int, end: int, reader: FrameReader | None = None
) -> Iterator[tuple[int, np.ndarray]]:
    """Frames [start, end) through `reader` when the caller has one, else with iter_frames()."""
    return reader.frames(start, end) if reader is not None else iter_frames(path, start, end)
