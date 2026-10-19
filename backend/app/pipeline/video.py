"""Reading video files: metadata, frame timestamps and frame ranges.

Frames are always streamed, never all loaded at once: a 2-hour 720p match is
far larger than memory.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import cv2
import numpy as np

from app.contracts.manifest import VideoInfo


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
