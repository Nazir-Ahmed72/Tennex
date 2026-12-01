"""WebSocket status updates and retrying a failed match (FR7.1, FR7.3, FR17.16, SEC-1)."""

import json

import pytest
from sqlalchemy import select
from starlette.websockets import WebSocketDisconnect

from app.api.routes import ws as ws_routes
from app.db import session as db_session
from app.db.models import Job, Match, MatchStatus, User, UserRole
from app.jobs import STALE_WORKER_MESSAGE


@pytest.fixture(autouse=True)
def fast_poll(monkeypatch):
    monkeypatch.setattr(ws_routes, "POLL_INTERVAL_S", 0.01)


def _uid(username: str) -> int:
    with db_session.get_session_factory()() as s:
        return s.scalars(select(User.id).where(User.username == username)).one()


def _match(owner_id: int, match_status: str = MatchStatus.COMPLETED.value, error: str | None = None,
           job: dict | None = None) -> int:
    """A match in the given state, with an optional job row (fields of Job)."""
    with db_session.get_session_factory()() as s:
        m = Match(title="m", owner_id=owner_id, status=match_status, error_message=error)
        s.add(m)
        s.flush()
        if job is not None:
            s.add(Job(match_id=m.id, **job))
        s.commit()
        return m.id


def _token(headers: dict[str, str]) -> str:
    return headers["Authorization"].removeprefix("Bearer ")


def _messages(ws) -> list[dict]:
    """Everything the server sends until it closes, then {"closed": <code>}."""
    out = []
    try:
        while True:
            out.append(json.loads(ws.receive_text()))
    except WebSocketDisconnect as exc:
        out.append({"closed": exc.code})
    return out


def _watch(client, match_id: int, first: dict) -> list[dict]:
    with client.websocket_connect(f"/ws/matches/{match_id}") as ws:
        ws.send_json(first)
        return _messages(ws)


def test_completed_match_sends_status_and_closes(client, auth_headers):
    headers = auth_headers("ali")
    mid = _match(_uid("ali"), "completed", job={"stage": "events", "status": "done", "progress": 1.0})
    msgs = _watch(client, mid, {"token": _token(headers)})
    assert msgs[0]["type"] == "status" and msgs[0]["match_id"] == mid and msgs[0]["schema_version"] == 1
    assert msgs[0]["payload"] == {"status": "completed", "progress": 1.0, "stage": "events",
                                  "message": "Processing finished"}
    assert msgs[1:] == [{"closed": 1000}]


def test_progress_changes_are_pushed_until_done(client, auth_headers, monkeypatch):
    headers = auth_headers("ali")
    mid = _match(_uid("ali"), "processing", job={"stage": "ball", "status": "running", "progress": 0.2, "pid": 1})
    steps = iter([("court", 0.5, "processing"), ("events", 1.0, "completed")])
    real_snapshot = ws_routes.snapshot

    def advancing(match_id):
        current = real_snapshot(match_id)
        step = next(steps, None)
        if step:  # the worker moves on between two polls
            with db_session.get_session_factory()() as s:
                job, match = s.scalars(select(Job)).one(), s.get(Match, match_id)
                job.stage, job.progress, match.status = step
                s.commit()
        return current

    monkeypatch.setattr(ws_routes, "snapshot", advancing)
    monkeypatch.setattr("app.jobs.pid_alive", lambda pid: True)
    msgs = _watch(client, mid, {"token": _token(headers)})
    stages = [(m["payload"]["stage"], m["payload"]["progress"]) for m in msgs if m.get("type") == "status"]
    assert stages == [("ball", 0.2), ("court", 0.5), ("events", 1.0)]
    assert msgs[-1] == {"closed": 1000}


def test_failed_match_sends_error_with_stage(client, auth_headers):
    headers = auth_headers("ali")
    reason = "Processing stopped at the court stage: boom"
    mid = _match(_uid("ali"), "failed", error=reason, job={"stage": "court", "status": "failed", "progress": 0.4})
    msgs = _watch(client, mid, {"token": _token(headers)})
    assert msgs[0]["payload"]["status"] == "failed" and msgs[0]["payload"]["message"] == reason
    assert msgs[1] == {**msgs[1], "type": "error", "payload": {"message": reason, "stage": "court"}}
    assert msgs[2] == {"closed": 1000}


def test_dead_worker_shows_as_failed(client, auth_headers):
    headers = auth_headers("ali")
    mid = _match(_uid("ali"), "processing", job={"stage": "ball", "status": "running", "pid": None})
    msgs = _watch(client, mid, {"token": _token(headers)})
    assert msgs[0]["payload"]["status"] == "failed"
    assert msgs[1]["payload"]["message"] == STALE_WORKER_MESSAGE


@pytest.mark.parametrize("role", [UserRole.GENERAL, UserRole.COACH, UserRole.BROADCASTER, UserRole.ORGANIZER])
def test_other_users_and_bad_tokens_are_refused(client, auth_headers, make_user, role):
    mid = _match(make_user("owner").id)
    intruder = auth_headers("intruder", role)
    assert _watch(client, mid, {"token": _token(intruder)}) == [{"closed": 4404}]
    assert _watch(client, 9999, {"token": _token(intruder)}) == [{"closed": 4404}]  # same as missing
    assert _watch(client, mid, {"token": "garbage"}) == [{"closed": 4404}]
    assert _watch(client, mid, {"nope": 1}) == [{"closed": 4401}]


def test_admin_may_watch_any_match(client, auth_headers, make_user):
    mid = _match(make_user("owner").id)
    msgs = _watch(client, mid, {"token": _token(auth_headers("root", UserRole.ADMIN))})
    assert msgs[0]["payload"]["status"] == "completed"


# ---------------------------------------------------------------- retry


def test_retry_queues_failed_match(client, auth_headers):
    headers = auth_headers("ali")
    mid = _match(_uid("ali"), "failed", error="boom", job={"status": "failed"})
    resp = client.post(f"/api/matches/{mid}/retry", headers=headers)
    assert resp.status_code == 200
    assert (resp.json()["status"], resp.json()["error_message"]) == ("queued", None)
    with db_session.get_session_factory()() as s:
        assert [j.status for j in s.scalars(select(Job).order_by(Job.id))] == ["failed", "queued"]
    assert client.post(f"/api/matches/{mid}/retry", headers=headers).status_code == 409  # already queued


def test_retry_refused_for_completed_and_foreign(client, auth_headers):
    auth_headers("ali")
    mid = _match(_uid("ali"), "completed")
    assert client.post(f"/api/matches/{mid}/retry", headers=auth_headers("other")).status_code == 404
    resp = client.post(f"/api/matches/{mid}/retry", headers=auth_headers("root", UserRole.ADMIN))
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "not_failed"
