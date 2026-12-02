"""Browser-playable video (refinement 6; SRS CI-6: the browser streams processed videos as H.264 MP4).

OpenCV can only write MPEG-4 part 2 ("mp4v"), which browsers do not play. Every video shown in the
web app is therefore converted with ffmpeg to H.264 (yuv420p, the pixel format browsers decode)
with "faststart" (the index at the front of the file, so playback starts before the whole file
has downloaded and seeking works with HTTP Range requests).

ffmpeg comes from PATH if installed, otherwise from the imageio-ffmpeg package (requirements.txt),
which ships a static ffmpeg binary, so nothing has to be installed by hand on Windows.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

# Quality/speed of the H.264 encode: CRF 23 is ffmpeg's default quality, "veryfast" keeps the
# encode of a 4-minute 720p clip at a few minutes on a laptop CPU.
H264_CRF = "23"
H264_PRESET = "veryfast"
BROWSER_FOURCCS = {"avc1", "h264", "H264", "AVC1"}
# Windows refuses to replace a file another process has open (e.g. the API streaming the old
# overlay to a browser); the rename is retried for a little while.
REPLACE_RETRIES = 20
REPLACE_WAIT_S = 0.5

Runner = Callable[..., subprocess.CompletedProcess]


class FfmpegMissing(RuntimeError):
    """No ffmpeg on PATH and the imageio-ffmpeg package is not installed."""


def find_ffmpeg() -> str:
    on_path = shutil.which("ffmpeg")
    if on_path:
        return on_path
    try:
        import imageio_ffmpeg
    except ImportError:
        raise FfmpegMissing(
            "ffmpeg was not found. Install the web requirements "
            "(.venv\\Scripts\\python -m pip install -r backend\\requirements.txt) or put ffmpeg on PATH."
        ) from None
    return imageio_ffmpeg.get_ffmpeg_exe()


def h264_command(ffmpeg: str, src: Path, dst: Path) -> list[str]:
    return [
        ffmpeg, "-y", "-loglevel", "error", "-i", str(src),
        "-c:v", "libx264", "-preset", H264_PRESET, "-crf", H264_CRF, "-pix_fmt", "yuv420p",
        "-movflags", "+faststart", "-an", str(dst),
    ]


def to_browser_mp4(src: Path, dst: Path, run: Runner = subprocess.run) -> Path:
    """Convert `src` to a browser-playable H.264 MP4 at `dst`.

    Writes a temporary file and renames it at the end, so `dst` is either the old file or the
    complete new one, never half written (the API may serve it at any moment). The temporary
    name includes this process id, so two conversions can never write into the same file.
    """
    tmp = dst.with_name(f"{dst.stem}.encoding-{os.getpid()}.mp4")
    result = run(h264_command(find_ffmpeg(), src, tmp), capture_output=True, text=True)
    if result.returncode != 0 or not tmp.is_file():
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"ffmpeg could not convert {src.name} to H.264: {result.stderr.strip()[-500:]}")
    replace_when_free(tmp, dst)
    return dst


def replace_when_free(src: Path, dst: Path, retries: int = REPLACE_RETRIES, wait_s: float = REPLACE_WAIT_S) -> None:
    for attempt in range(retries):
        try:
            src.replace(dst)
            return
        except PermissionError:
            if attempt == retries - 1:
                src.unlink(missing_ok=True)
                raise
            time.sleep(wait_s)


def is_browser_playable(path: Path) -> bool:
    """True when the file's video codec is H.264 (checked with OpenCV, which reads the header only)."""
    import cv2

    cap = cv2.VideoCapture(str(path))
    try:
        if not cap.isOpened():
            return False
        code = int(cap.get(cv2.CAP_PROP_FOURCC))
    finally:
        cap.release()
    fourcc = "".join(chr((code >> (8 * i)) & 0xFF) for i in range(4))
    return fourcc in BROWSER_FOURCCS
