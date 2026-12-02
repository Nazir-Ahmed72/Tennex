"""The overlay video of a processed match, made on this PC for the browser (refinement 6, CI-6).

After a match is completed (on this PC or on Colab), the web app asks for its overlay: the video
with the ball, bounces, court and players drawn from the stored tracks. This module starts
scripts/render_tracks.py for it as a separate background process (with this API's own Python,
the web environment: drawing needs no models) and reports where it is:

    missing    no browser-playable overlay yet (none made, or an old mp4v one from the CLI)
    rendering  the render process is running
    ready      data/media/<id>/tracks_overlay.mp4 is an H.264 file the browser can play
    failed     the last render stopped without a video; `message` has the reason from its log

Rendering on the PC, not on Colab, keeps the large overlay file (hundreds of MB for a few minutes
of 720p) off Google Drive: only the small track files travel. The render process writes its
output with a rename at the very end, so the API never serves half a file.

A marker file data/media/<id>/overlay_render.json holds the process id while it runs; the output
of the process goes to logs/overlay_<id>.log.
"""

from __future__ import annotations

import enum
import json
import subprocess
import sys
import threading
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from app.config import REPO_ROOT, Settings
from app.jobs import pid_alive
from app.storage import match_dir, overlay_path, track_path
from app.video_encode import is_browser_playable

RENDER_SCRIPT = REPO_ROOT / "scripts" / "render_tracks.py"
MARKER_NAME = "overlay_render.json"
LOG_TAIL_CHARS = 400

# Same Windows flags as the local worker: own process group, no console window.
_CREATE_NEW_PROCESS_GROUP = 0x00000200
_CREATE_NO_WINDOW = 0x08000000

# (settings, match_id) -> pid of the started render process. Tests pass a fake one.
Launcher = Callable[[Settings, int], int]

# Two requests for the same overlay can arrive together (two browser tabs; React runs page effects
# twice in development). Both would see "missing" and start a render, and the two processes would
# write over each other's files, leaving a corrupted video (seen 2026-12-03 on matches 4 and 5).
# The API is one process, so a lock around check-and-start is enough.
_START_LOCK = threading.Lock()


class OverlayState(str, enum.Enum):
    MISSING = "missing"
    RENDERING = "rendering"
    READY = "ready"
    FAILED = "failed"


def _marker(settings: Settings, match_id: int) -> Path:
    return match_dir(settings.data_dir, "media", match_id) / MARKER_NAME


def log_path(settings: Settings, match_id: int) -> Path:
    return settings.log_dir / f"overlay_{match_id}.log"


def _last_log_line(settings: Settings, match_id: int) -> str:
    path = log_path(settings, match_id)
    if not path.is_file():
        return "the render process stopped without a message"
    lines = [ln.strip() for ln in path.read_text(encoding="utf-8", errors="replace").splitlines() if ln.strip()]
    return (lines[-1] if lines else "the render process stopped without a message")[-LOG_TAIL_CHARS:]


def overlay_status(settings: Settings, match_id: int) -> tuple[OverlayState, str | None]:
    """(state, message). The message explains a failure."""
    marker = _marker(settings, match_id)
    if marker.is_file():
        try:
            pid = int(json.loads(marker.read_text(encoding="utf-8"))["pid"])
        except (ValueError, KeyError, TypeError):
            pid = None
        if pid_alive(pid):
            return OverlayState.RENDERING, None
        marker.unlink(missing_ok=True)
        video = overlay_path(settings.data_dir, match_id)
        if not (video.is_file() and is_browser_playable(video)):
            # Remember the failure until the next attempt, so the page can show why.
            _failed_marker(settings, match_id).write_text(_last_log_line(settings, match_id), encoding="utf-8")
    video = overlay_path(settings.data_dir, match_id)
    if video.is_file() and is_browser_playable(video):
        return OverlayState.READY, None
    failed = _failed_marker(settings, match_id)
    if failed.is_file():
        return OverlayState.FAILED, failed.read_text(encoding="utf-8")
    return OverlayState.MISSING, None


def _failed_marker(settings: Settings, match_id: int) -> Path:
    return match_dir(settings.data_dir, "media", match_id, create=True) / "overlay_failed.txt"


def can_render(settings: Settings, match_id: int) -> bool:
    """The tracks a render reads are there (the match has been processed)."""
    return all(track_path(settings.data_dir, match_id, t).is_file() for t in ("frames", "ball", "court", "players"))


def popen_render(settings: Settings, match_id: int) -> int:
    """Start scripts/render_tracks.py with this Python, detached; output to logs/overlay_<id>.log."""
    settings.log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_path(settings, match_id).open("ab")
    flags = (_CREATE_NEW_PROCESS_GROUP | _CREATE_NO_WINDOW) if sys.platform == "win32" else 0
    try:
        process = subprocess.Popen(  # noqa: S603 (fixed executable and arguments, no shell)
            [sys.executable, str(RENDER_SCRIPT), "--match-id", str(match_id), "--data-dir", str(settings.data_dir)],
            cwd=str(REPO_ROOT), stdout=log_file, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
            creationflags=flags, start_new_session=sys.platform != "win32",
        )
    finally:
        log_file.close()
    return process.pid


def start_render(settings: Settings, match_id: int, launcher: Launcher | None = None) -> OverlayState:
    """Start a render unless the overlay is ready or already rendering. Returns the new state.

    Check and start happen under one lock and the marker is written before the lock is released,
    so at most one render per match runs at a time.
    """
    with _START_LOCK:
        state, _ = overlay_status(settings, match_id)
        if state in (OverlayState.READY, OverlayState.RENDERING):
            return state
        _failed_marker(settings, match_id).unlink(missing_ok=True)
        pid = (launcher or popen_render)(settings, match_id)
        marker = _marker(settings, match_id)
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(json.dumps({"pid": pid, "started_at": datetime.now(timezone.utc).isoformat()}),
                          encoding="utf-8")
        return OverlayState.RENDERING
