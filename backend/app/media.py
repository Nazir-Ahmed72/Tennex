"""Quick checks of an uploaded video file, used by the API before a match is queued (FR6.5, FR6.6).

Only the header and the first frame are read, so the check takes well under a second even for a
2-hour match. The exact frame count needs a full decode and is done later by Module 1 in the
worker (app.pipeline.video.probe_video). Uses OpenCV only: safe for the web environment.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import cv2


class InvalidVideo(ValueError):
    """The file is not a video OpenCV can decode."""


@dataclass(frozen=True)
class VideoCheck:
    fps: float
    width: int
    height: int
    duration_s: float | None  # from the header's frame count estimate; None if the header has none


def inspect_video(path: Path) -> VideoCheck:
    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            raise InvalidVideo("The file cannot be read as a video")
        ok, frame = cap.read()
        if not ok or frame is None:
            raise InvalidVideo("The video has no readable frames")
        fps = float(cap.get(cv2.CAP_PROP_FPS) or 0.0)
        if fps <= 0:
            raise InvalidVideo("The video has no frame rate in its header")
        height, width = frame.shape[:2]
        estimate = float(cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0.0)
    finally:
        cap.release()
    return VideoCheck(fps=fps, width=int(width), height=int(height),
                      duration_s=round(estimate / fps, 3) if estimate > 0 else None)
