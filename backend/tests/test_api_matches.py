"""Upload, list, delete, results and video streaming (FR5, FR6, FR22.7-FR22.10, SEC-1, SEC-10)."""

from datetime import date, timedelta
from pathlib import Path

import cv2
import numpy as np
import pytest
from sqlalchemy import select

from app.api.routes import matches as matches_routes
from app.contracts.events import Event, EventSource, EventType
from app.contracts.game_state import GameState, MatchPhase
from app.db import session as db_session
from app.db.models import Job, JobStatus, Match, Tournament, User, UserRole, Visibility
from app.db.records import event_to_row, state_to_row
from app.storage import overlay_path, raw_video_path

NON_ADMIN_ROLES = [UserRole.GENERAL, UserRole.COACH, UserRole.BROADCASTER, UserRole.ORGANIZER]


@pytest.fixture(scope="module")
def mp4_bytes(tmp_path_factory) -> bytes:
    """A real 10-frame MP4 (64x48, 25 fps) that OpenCV can decode."""
    path = tmp_path_factory.mktemp("video") / "clip.mp4"
    writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"mp4v"), 25, (64, 48))
    for i in range(10):
        writer.write(np.full((48, 64, 3), i * 20, np.uint8))
    writer.release()
    return path.read_bytes()


def _form(**overrides) -> dict:
    return {"player1_name": "Alcaraz", "player2_name": "Sinner"} | overrides


def _upload(client, headers, content: bytes, filename: str = "final.mp4", **fields):
    return client.post("/api/matches", headers=headers, data=_form(**fields),
                       files={"video": (filename, content, "video/mp4")})


def _data_dir(client) -> Path:
    return client.app.state.settings.data_dir


def _uid(username: str) -> int:
    with db_session.get_session_factory()() as s:
        return s.scalars(select(User.id).where(User.username == username)).one()


def _add_match(owner_id: int, **kw) -> int:
    with db_session.get_session_factory()() as s:
        m = Match(title=kw.pop("title", "m"), owner_id=owner_id, **kw)
        s.add(m)
        s.commit()
        return m.id


# ---------------------------------------------------------------- upload


def test_upload_stores_video_and_queues_job(client, auth_headers, mp4_bytes):
    resp = _upload(client, auth_headers("ali"), mp4_bytes, surface="clay", best_of="5",
                   match_date=str(date.today()))
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "queued" and body["visibility"] == "private"
    assert body["title"] == "Alcaraz vs Sinner" and body["source_uri"] == "final.mp4"
    assert (body["surface"], body["best_of"], body["fps"], body["width"], body["height"]) == ("clay", 5, 25.0, 64, 48)
    assert body["owner_id"] == _uid("ali")

    stored = raw_video_path(_data_dir(client), body["id"])
    assert stored.read_bytes() == mp4_bytes
    assert not stored.with_suffix(".part").exists()
    with db_session.get_session_factory()() as s:
        job = s.scalars(select(Job)).one()
        assert (job.match_id, job.status, job.progress) == (body["id"], JobStatus.QUEUED.value, 0.0)


def test_upload_needs_sign_in(client, mp4_bytes):
    resp = client.post("/api/matches", data=_form(), files={"video": ("a.mp4", mp4_bytes, "video/mp4")})
    assert resp.status_code == 401


@pytest.mark.parametrize("filename", ["match.avi", "match.mov", "match", "match.mp4.exe"])
def test_upload_refuses_non_mp4_names(client, auth_headers, mp4_bytes, filename):
    resp = _upload(client, auth_headers("ali"), mp4_bytes, filename=filename)
    assert resp.status_code == 422 and resp.json()["detail"]["field"] == "video"


@pytest.mark.parametrize("content", [b"not a video at all" * 100, b""])
def test_upload_refuses_unreadable_file_and_leaves_nothing(client, auth_headers, content):
    resp = _upload(client, auth_headers("ali"), content)
    assert resp.status_code == 422 and resp.json()["detail"]["field"] == "video"
    with db_session.get_session_factory()() as s:
        assert s.scalars(select(Match)).all() == [] and s.scalars(select(Job)).all() == []
    assert not (_data_dir(client) / "raw").exists() or not any((_data_dir(client) / "raw").iterdir())


def test_upload_refuses_file_over_limit(client, auth_headers, mp4_bytes, monkeypatch):
    monkeypatch.setattr(matches_routes, "MAX_UPLOAD_BYTES", 500)
    monkeypatch.setattr(matches_routes, "COPY_CHUNK_BYTES", 100)
    resp = _upload(client, auth_headers("ali"), mp4_bytes)
    assert resp.status_code == 413 and resp.json()["detail"]["code"] == "file_too_large"
    with db_session.get_session_factory()() as s:
        assert s.scalars(select(Match)).all() == []


def test_upload_refuses_huge_content_length_before_reading(client, auth_headers, mp4_bytes, monkeypatch):
    monkeypatch.setattr(matches_routes, "MAX_UPLOAD_BYTES", 10)
    monkeypatch.setattr(matches_routes, "MULTIPART_OVERHEAD_BYTES", 0)
    assert _upload(client, auth_headers("ali"), mp4_bytes).status_code == 413


@pytest.mark.parametrize(
    "fields,field",
    [
        ({"player1_name": "A"}, "player1_name"),
        ({"player2_name": "x" * 61}, "player2_name"),
        ({"player1_name": "  A  "}, "player1_name"),
        ({"best_of": "4"}, "best_of"),
        ({"surface": "carpet"}, "surface"),
        ({"match_date": str(date.today() + timedelta(days=1))}, "match_date"),
        ({"round": "final"}, "round"),
    ],
)
def test_upload_field_validation(client, auth_headers, mp4_bytes, fields, field):
    resp = _upload(client, auth_headers("ali"), mp4_bytes, **fields)
    assert resp.status_code == 422, resp.text
    detail = resp.json()["detail"]
    named = detail.get("field") if isinstance(detail, dict) else [e["loc"][-1] for e in detail]
    assert field in (named if isinstance(named, list) else [named])


def test_missing_player_names_refused(client, auth_headers, mp4_bytes):
    resp = client.post("/api/matches", headers=auth_headers("ali"), data={},
                       files={"video": ("a.mp4", mp4_bytes, "video/mp4")})
    assert resp.status_code == 422
    assert {"player1_name", "player2_name"} <= {e["loc"][-1] for e in resp.json()["detail"]}


def _tournament(organizer_id: int) -> int:
    with db_session.get_session_factory()() as s:
        t = Tournament(organizer_id=organizer_id, name="Campus Open")
        s.add(t)
        s.commit()
        return t.id


def test_organizer_assigns_own_tournament_and_round(client, auth_headers, mp4_bytes):
    headers = auth_headers("org", UserRole.ORGANIZER)
    tid = _tournament(_uid("org"))
    resp = _upload(client, headers, mp4_bytes, tournament_id=str(tid), round="sf")
    assert resp.status_code == 201 and (resp.json()["tournament_id"], resp.json()["round"]) == (tid, "sf")


def test_organizer_cannot_use_another_organizers_tournament(client, auth_headers, make_user, mp4_bytes):
    other = make_user("org2", role=UserRole.ORGANIZER)
    resp = _upload(client, auth_headers("org", UserRole.ORGANIZER), mp4_bytes, tournament_id=str(_tournament(other.id)))
    assert resp.status_code == 422 and resp.json()["detail"]["field"] == "tournament_id"


def test_non_organizer_cannot_assign_tournament(client, auth_headers, make_user, mp4_bytes):
    tid = _tournament(make_user("org", role=UserRole.ORGANIZER).id)
    resp = _upload(client, auth_headers("coachy", UserRole.COACH), mp4_bytes, tournament_id=str(tid))
    assert resp.status_code == 422 and resp.json()["detail"]["field"] == "tournament_id"


def test_upload_sets_aside_leftover_folders(client, auth_headers, mp4_bytes):
    data_dir = _data_dir(client)
    old = data_dir / "tracks" / "1" / "manifest.json"
    old.parent.mkdir(parents=True)
    old.write_text("{}")
    resp = _upload(client, auth_headers("ali"), mp4_bytes)
    assert resp.status_code == 201 and resp.json()["id"] == 1
    assert not (data_dir / "tracks" / "1").exists()
    kept = list((data_dir / "orphans").glob("tracks_1_*/manifest.json"))
    assert len(kept) == 1 and kept[0].read_text() == "{}"


# ---------------------------------------------------------------- lists


def test_list_shows_only_own_matches_newest_first(client, auth_headers, mp4_bytes):
    ali, bob = auth_headers("ali"), auth_headers("bob")
    first = _upload(client, ali, mp4_bytes, title="first").json()["id"]
    second = _upload(client, ali, mp4_bytes, title="second").json()["id"]
    _upload(client, bob, mp4_bytes, title="bobs")
    assert [m["id"] for m in client.get("/api/matches", headers=ali).json()] == [second, first]
    assert [m["title"] for m in client.get("/api/matches", headers=bob).json()] == ["bobs"]


def test_admin_list_shows_all(client, auth_headers, mp4_bytes):
    _upload(client, auth_headers("ali"), mp4_bytes)
    _upload(client, auth_headers("bob"), mp4_bytes)
    assert len(client.get("/api/matches", headers=auth_headers("root", UserRole.ADMIN)).json()) == 2


def test_list_search_and_status_filter(client, auth_headers):
    headers = auth_headers("ali")
    uid = _uid("ali")
    _add_match(uid, title="Final", player1_name="Nadal", player2_name="Federer", status="completed")
    _add_match(uid, title="Semi", player1_name="Murray", player2_name="Djokovic")
    assert [m["title"] for m in client.get("/api/matches", params={"q": "fed"}, headers=headers).json()] == ["Final"]
    done = client.get("/api/matches", params={"status": "completed"}, headers=headers).json()
    assert [m["title"] for m in done] == ["Final"]
    assert client.get("/api/matches", params={"status": "nope"}, headers=headers).status_code == 422


def test_public_list_needs_no_login_and_hides_private(client, make_user):
    owner = make_user("ali").id
    _add_match(owner, title="published", visibility=Visibility.PUBLIC.value)
    _add_match(owner, title="private")
    resp = client.get("/api/matches/public")
    assert resp.status_code == 200
    assert [m["title"] for m in resp.json()] == ["published"]
    assert "owner_id" not in resp.json()[0] and "error_message" not in resp.json()[0]


# ---------------------------------------------------------------- delete


def test_owner_deletes_match_and_files(client, auth_headers, mp4_bytes):
    headers = auth_headers("ali")
    mid = _upload(client, headers, mp4_bytes).json()["id"]
    assert client.delete(f"/api/matches/{mid}", headers=headers).status_code == 204
    assert client.get(f"/api/matches/{mid}", headers=headers).status_code == 404
    assert not raw_video_path(_data_dir(client), mid).parent.exists()
    with db_session.get_session_factory()() as s:
        assert s.scalars(select(Job)).all() == []


def test_cannot_delete_while_processing(client, auth_headers, mp4_bytes):
    headers = auth_headers("ali")
    mid = _upload(client, headers, mp4_bytes).json()["id"]
    with db_session.get_session_factory()() as s:
        s.scalars(select(Job)).one().status = JobStatus.RUNNING.value
        s.commit()
    resp = client.delete(f"/api/matches/{mid}", headers=headers)
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "match_processing"


# ---------------------------------------------------------------- events and game states


def _event(match_id: int, t_ms: int, **kw) -> Event:
    base = dict(match_id=match_id, type=EventType.ACE, frame_idx=t_ms // 40, t_ms=t_ms, player_id=1,
                serve_number=1, ends_point=True, point_winner=1)
    return Event(**(base | kw))


def _state(match_id: int, after: str | None, p1_points: int) -> GameState:
    display = ("0", "15", "30", "40")
    return GameState(match_id=match_id, after_event_id=after, points=(p1_points, 0),
                     point_display=(display[p1_points], "0"), games=(0, 0), sets_won=(0, 0), server=1,
                     serve_number=1, serve_side="deuce" if p1_points % 2 == 0 else "ad",
                     phase=MatchPhase.IN_PROGRESS if p1_points else MatchPhase.NOT_STARTED)


def test_events_and_states_in_time_order_without_superseded(client, auth_headers):
    headers = auth_headers("ali")
    mid = _add_match(_uid("ali"))
    late, early = _event(mid, 9000), _event(mid, 2000)
    fix = _event(mid, 9000, type=EventType.FAULT, ends_point=False, point_winner=None,
                 source=EventSource.MANUAL, supersedes=late.event_id)
    with db_session.get_session_factory()() as s:
        s.add_all([event_to_row(late), event_to_row(early), event_to_row(fix)])
        s.add_all([state_to_row(_state(mid, early.event_id, 1), 2000), state_to_row(_state(mid, None, 0), 0)])
        s.commit()

    events = client.get(f"/api/matches/{mid}/events", headers=headers).json()
    assert [(e["event_id"], e["t_ms"]) for e in events] == [(early.event_id, 2000), (fix.event_id, 9000)]
    assert Event.model_validate(events[1]) == fix

    states = client.get(f"/api/matches/{mid}/game_states", headers=headers).json()
    assert [s["t_ms"] for s in states] == [0, 2000]
    assert states[1]["state"]["point_display"] == ["15", "0"]


# ---------------------------------------------------------------- video streaming


def test_video_supports_range_requests(client, auth_headers, mp4_bytes):
    headers = auth_headers("ali")
    mid = _upload(client, headers, mp4_bytes).json()["id"]
    full = client.get(f"/api/matches/{mid}/video", headers=headers)
    assert full.status_code == 200 and full.content == mp4_bytes
    assert full.headers["accept-ranges"] == "bytes" and full.headers["content-type"] == "video/mp4"

    part = client.get(f"/api/matches/{mid}/video", headers=headers | {"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.content == mp4_bytes[100:200]
    assert part.headers["content-range"] == f"bytes 100-199/{len(mp4_bytes)}"

    tail = client.get(f"/api/matches/{mid}/video", headers=headers | {"Range": f"bytes={len(mp4_bytes) + 5}-"})
    assert tail.status_code == 416


def test_overlay_served_when_rendered(client, auth_headers):
    headers = auth_headers("ali")
    mid = _add_match(_uid("ali"))
    resp = client.get(f"/api/matches/{mid}/overlay", headers=headers)
    assert resp.status_code == 404 and resp.json()["detail"]["code"] == "overlay_not_found"
    path = overlay_path(_data_dir(client), mid)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"0123456789")
    part = client.get(f"/api/matches/{mid}/overlay", headers=headers | {"Range": "bytes=2-4"})
    assert part.status_code == 206 and part.content == b"234"


def test_video_path_outside_data_dir_refused(client, auth_headers):
    outside = _data_dir(client).parent / "outside.mp4"  # exists, but is not under DATA_DIR
    outside.write_bytes(b"x")
    headers = auth_headers("ali")
    mid = _add_match(_uid("ali"), video_path="../outside.mp4")
    assert client.get(f"/api/matches/{mid}/video", headers=headers).status_code == 404


# ---------------------------------------------------------------- ownership on every match endpoint


MATCH_ENDPOINTS = [
    ("get", ""),
    ("delete", ""),
    ("get", "/events"),
    ("get", "/game_states"),
    ("get", "/video"),
    ("get", "/overlay"),
]


@pytest.mark.parametrize("role", NON_ADMIN_ROLES)
@pytest.mark.parametrize("method,suffix", MATCH_ENDPOINTS)
def test_other_users_cannot_reach_any_match_endpoint(client, auth_headers, make_user, mp4_bytes, role,
                                                     method, suffix):
    owner = auth_headers("owner")
    mid = _upload(client, owner, mp4_bytes).json()["id"]
    resp = getattr(client, method)(f"/api/matches/{mid}{suffix}", headers=auth_headers("intruder", role))
    assert resp.status_code == 404 and resp.json()["detail"]["code"] == "match_not_found"
    assert client.get(f"/api/matches/{mid}", headers=owner).status_code == 200  # still there


@pytest.mark.parametrize("method,suffix", MATCH_ENDPOINTS)
def test_match_endpoints_need_sign_in(client, make_user, method, suffix):
    mid = _add_match(make_user("owner").id)
    assert getattr(client, method)(f"/api/matches/{mid}{suffix}").status_code == 401


@pytest.mark.parametrize("method,suffix", [m for m in MATCH_ENDPOINTS if m[0] == "get"])
def test_admin_reaches_every_match_endpoint(client, auth_headers, mp4_bytes, method, suffix):
    mid = _upload(client, auth_headers("owner"), mp4_bytes).json()["id"]
    resp = getattr(client, method)(f"/api/matches/{mid}{suffix}", headers=auth_headers("root", UserRole.ADMIN))
    assert resp.status_code != 404 or resp.json()["detail"]["code"] != "match_not_found"
