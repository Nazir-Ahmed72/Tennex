"""Browser video (refinement 6, CI-6): media tokens, the H.264 conversion and the overlay render
started from the API. The render process itself is replaced by a fake launcher."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np
import pytest
from sqlalchemy import select

from app import overlay
from app.db import session as db_session
from app.db.models import Match, MatchStatus, User
from app.overlay import OverlayState
from app.security import (
    TokenError,
    create_access_token,
    create_media_token,
    decode_access_token,
    decode_media_token,
)
from app.storage import match_dir, overlay_path, track_path
from app.video_encode import h264_command, is_browser_playable, to_browser_mp4

SECRET = "s" * 40


def _write_video(path: Path, fourcc: str = "mp4v", frames: int = 10) -> Path:
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*fourcc), 25, (64, 48))
    for i in range(frames):
        writer.write(np.full((48, 64, 3), i * 20, np.uint8))
    writer.release()
    return path


def _uid(username: str) -> int:
    with db_session.get_session_factory()() as s:
        return s.scalars(select(User.id).where(User.username == username)).one()


def _add_match(owner_id: int, status: MatchStatus = MatchStatus.COMPLETED, video_path: str | None = None) -> int:
    with db_session.get_session_factory()() as s:
        m = Match(title="m", owner_id=owner_id, status=status.value, video_path=video_path)
        s.add(m)
        s.commit()
        return m.id


def _settings(client):
    return client.app.state.settings


def _add_tracks(settings, match_id: int) -> None:
    for t in ("frames", "ball", "court", "players"):
        track_path(settings.data_dir, match_id, t, create_dir=True).write_bytes(b"x")


def _media_token(client, headers, match_id: int) -> str:
    resp = client.post(f"/api/matches/{match_id}/media_token", headers=headers)
    assert resp.status_code == 200, resp.text
    return resp.json()["token"]


# ---------------------------------------------------------------- media tokens


def test_media_token_round_trip_is_bound_to_one_match():
    token = create_media_token(7, 3, SECRET)
    assert decode_media_token(token, SECRET, 3) == 7
    with pytest.raises(TokenError):
        decode_media_token(token, SECRET, 4)


def test_media_token_is_not_a_login_token_and_the_reverse():
    with pytest.raises(TokenError):
        decode_access_token(create_media_token(7, 3, SECRET), SECRET)
    with pytest.raises(TokenError):
        decode_media_token(create_access_token(7, "general", SECRET, 30), SECRET, 3)


def test_expired_media_token_is_refused():
    old = datetime.now(timezone.utc) - timedelta(hours=10)
    with pytest.raises(TokenError):
        decode_media_token(create_media_token(7, 3, SECRET, now=old), SECRET, 3)


def test_video_plays_with_a_media_token_in_the_url(client, auth_headers):
    headers = auth_headers("ali")
    settings = _settings(client)
    match_id = _add_match(_uid("ali"))
    video = overlay_path(settings.data_dir, match_id)
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"0123456789")
    token = _media_token(client, headers, match_id)
    resp = client.get(f"/api/matches/{match_id}/overlay?token={token}", headers={"Range": "bytes=2-5"})
    assert resp.status_code == 206 and resp.content == b"2345"
    assert client.get(f"/api/matches/{match_id}/overlay").status_code == 401  # no token at all


def test_media_token_opens_nothing_else(client, auth_headers):
    headers = auth_headers("ali")
    first, second = _add_match(_uid("ali")), _add_match(_uid("ali"))
    token = _media_token(client, headers, first)
    assert client.get(f"/api/matches/{second}/overlay?token={token}").status_code == 401  # other match
    assert client.get(f"/api/matches/{first}", headers={"Authorization": f"Bearer {token}"}).status_code == 401


def test_media_token_for_someone_elses_match_is_404(client, auth_headers):
    auth_headers("owner")
    headers = auth_headers("other")
    match_id = _add_match(_uid("owner"))
    assert client.post(f"/api/matches/{match_id}/media_token", headers=headers).status_code == 404


# ---------------------------------------------------------------- H.264 conversion


def test_ffmpeg_command_makes_browser_friendly_h264():
    cmd = h264_command("ffmpeg", Path("in.mp4"), Path("out.mp4"))
    assert cmd[cmd.index("-c:v") + 1] == "libx264"
    assert cmd[cmd.index("-pix_fmt") + 1] == "yuv420p"
    assert cmd[cmd.index("-movflags") + 1] == "+faststart"


def test_failed_conversion_leaves_no_file(tmp_path):
    dst = tmp_path / "out.mp4"

    def failing(cmd, **_kw):
        Path(cmd[-1]).write_bytes(b"half")
        return SimpleNamespace(returncode=1, stderr="boom")

    with pytest.raises(RuntimeError, match="boom"):
        to_browser_mp4(tmp_path / "in.mp4", dst, run=failing)
    assert list(tmp_path.iterdir()) == []


def test_real_conversion_gives_a_file_the_browser_plays(tmp_path):
    """Uses the bundled ffmpeg (imageio-ffmpeg), like the app does."""
    src = _write_video(tmp_path / "raw.mp4")
    assert not is_browser_playable(src)  # OpenCV's mp4v
    out = to_browser_mp4(src, tmp_path / "out.mp4")
    assert is_browser_playable(out)


# ---------------------------------------------------------------- overlay render from the API


@pytest.fixture
def fake_render(monkeypatch):
    """A launcher that 'starts' a process; `alive` decides whether it is still running."""
    state = SimpleNamespace(alive=True, calls=[])
    monkeypatch.setattr(overlay, "popen_render", lambda s, m: state.calls.append(m) or 4321)
    monkeypatch.setattr(overlay, "pid_alive", lambda pid: state.alive and pid == 4321)
    return state


def test_overlay_render_starts_and_becomes_ready(client, auth_headers, fake_render):
    headers = auth_headers("ali")
    settings = _settings(client)
    match_id = _add_match(_uid("ali"))
    _add_tracks(settings, match_id)
    status_url = f"/api/matches/{match_id}/overlay/status"
    assert client.get(status_url, headers=headers).json() == {"state": "missing", "message": None, "can_render": True}

    resp = client.post(f"/api/matches/{match_id}/overlay", headers=headers)
    assert resp.status_code == 202 and resp.json()["state"] == "rendering"
    client.post(f"/api/matches/{match_id}/overlay", headers=headers)  # asking again starts nothing new
    assert fake_render.calls == [match_id]

    to_browser_mp4(_write_video(settings.data_dir / "raw.mp4"), overlay_path(settings.data_dir, match_id))
    fake_render.alive = False
    assert client.get(status_url, headers=headers).json()["state"] == "ready"


def test_render_that_dies_without_a_video_reports_why(client, auth_headers, fake_render):
    headers = auth_headers("ali")
    settings = _settings(client)
    match_id = _add_match(_uid("ali"))
    _add_tracks(settings, match_id)
    client.post(f"/api/matches/{match_id}/overlay", headers=headers)
    overlay.log_path(settings, match_id).write_text("drawing...\nRuntimeError: disk full\n", encoding="utf-8")
    fake_render.alive = False
    body = client.get(f"/api/matches/{match_id}/overlay/status", headers=headers).json()
    assert body["state"] == "failed" and "disk full" in body["message"]
    fake_render.alive = True  # a new attempt clears the failure
    assert client.post(f"/api/matches/{match_id}/overlay", headers=headers).json()["state"] == "rendering"
    assert len(fake_render.calls) == 2


def test_old_mp4v_overlay_counts_as_missing(client, auth_headers, fake_render):
    headers = auth_headers("ali")
    settings = _settings(client)
    match_id = _add_match(_uid("ali"))
    video = overlay_path(settings.data_dir, match_id)
    video.parent.mkdir(parents=True, exist_ok=True)
    _write_video(video)
    assert client.get(f"/api/matches/{match_id}/overlay/status", headers=headers).json()["state"] == "missing"


def test_overlay_needs_a_processed_match(client, auth_headers, fake_render):
    headers = auth_headers("ali")
    settings = _settings(client)
    queued = _add_match(_uid("ali"), status=MatchStatus.QUEUED)
    _add_tracks(settings, queued)
    no_tracks = _add_match(_uid("ali"))
    for match_id in (queued, no_tracks):
        assert client.post(f"/api/matches/{match_id}/overlay", headers=headers).status_code == 409
    assert fake_render.calls == []


def test_marker_records_the_process(client, auth_headers, fake_render):
    headers = auth_headers("ali")
    settings = _settings(client)
    match_id = _add_match(_uid("ali"))
    _add_tracks(settings, match_id)
    client.post(f"/api/matches/{match_id}/overlay", headers=headers)
    marker = match_dir(settings.data_dir, "media", match_id) / overlay.MARKER_NAME
    assert json.loads(marker.read_text())["pid"] == 4321
    assert overlay.overlay_status(settings, match_id)[0] == OverlayState.RENDERING


def test_requests_arriving_together_start_only_one_render(client, auth_headers, monkeypatch):
    """Regression (2026-12-03): two simultaneous requests started two renders that corrupted the video."""
    import threading
    import time

    settings = _settings(client)
    auth_headers("ali")
    match_id = _add_match(_uid("ali"))
    _add_tracks(settings, match_id)
    launches = []

    def slow_launcher(s, m):
        time.sleep(0.2)  # the window in which a second request used to slip through
        launches.append(m)
        return 4321

    monkeypatch.setattr(overlay, "pid_alive", lambda pid: pid == 4321)
    results = []
    threads = [threading.Thread(target=lambda: results.append(overlay.start_render(settings, match_id, slow_launcher)))
               for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert launches == [match_id]
    assert set(results) == {OverlayState.RENDERING}


def test_replace_waits_while_the_target_is_busy(tmp_path, monkeypatch):
    from app import video_encode

    src, dst = tmp_path / "new.mp4", tmp_path / "out.mp4"
    src.write_bytes(b"new")
    real_replace = Path.replace
    attempts = []

    def flaky_replace(self, target):
        attempts.append(1)
        if len(attempts) < 3:
            raise PermissionError("in use")
        return real_replace(self, target)

    monkeypatch.setattr(Path, "replace", flaky_replace)
    video_encode.replace_when_free(src, dst, wait_s=0)
    assert dst.read_bytes() == b"new" and len(attempts) == 3


def test_two_conversions_use_different_temporary_files(tmp_path, monkeypatch):
    from app import video_encode

    seen = []

    def fake_run(cmd, **_kw):
        seen.append(Path(cmd[-1]).name)
        Path(cmd[-1]).write_bytes(b"x")
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr(video_encode.os, "getpid", lambda: 111)
    to_browser_mp4(tmp_path / "a.mp4", tmp_path / "out.mp4", run=fake_run)
    monkeypatch.setattr(video_encode.os, "getpid", lambda: 222)
    to_browser_mp4(tmp_path / "a.mp4", tmp_path / "out.mp4", run=fake_run)
    assert seen == ["out.encoding-111.mp4", "out.encoding-222.mp4"]
