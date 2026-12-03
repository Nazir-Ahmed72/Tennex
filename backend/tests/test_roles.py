"""Role features from the SRS (Table 2.2, UI-2): Tournament Organizer (M13, FR13), administrator
account management (M14, FR14.4) and publishing (M15, FR15), public matches for viewers (M3/M4,
FR3/FR4), and My Matches filters (FR5.2, FR5.3, FR6.8)."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app import overlay
from app.db import session as db_session
from app.db.models import Job, JobStatus, Match, MatchStatus, Tournament, User, UserRole, Visibility
from app.storage import overlay_path

TEST_PASSWORD = "secret123"  # conftest's password for accounts made by make_user / auth_headers


def _uid(username: str) -> int:
    with db_session.get_session_factory()() as s:
        return s.scalars(select(User.id).where(User.username == username)).one()


def _match(owner: str, **kw) -> int:
    with db_session.get_session_factory()() as s:
        m = Match(title=kw.pop("title", f"{owner} match"), owner_id=_uid(owner),
                  status=kw.pop("status", MatchStatus.COMPLETED.value), **kw)
        s.add(m)
        s.commit()
        return m.id


def _tournament(client, headers, name="Spring Open", **kw):
    resp = client.post("/api/tournaments", headers=headers, json={"name": name, **kw})
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------- Tournament Organizer (FR13)


def test_organizer_creates_and_lists_tournaments_with_counts(client, auth_headers):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    t = _tournament(client, org, start_date="2026-11-01", end_date="2026-11-05", venue="Islamabad")
    assert (t["venue"], t["match_count"]) == ("Islamabad", 0)
    _match("olivia", tournament_id=t["id"], round="final")
    _match("olivia", tournament_id=t["id"], round="sf")
    _match("olivia")  # no tournament: "Other matches"
    body = client.get("/api/tournaments", headers=org).json()
    assert [(x["name"], x["match_count"]) for x in body["tournaments"]] == [("Spring Open", 2)]
    assert body["other_matches"] == 1


def test_tournament_names_are_unique_per_organizer_and_dates_ordered(client, auth_headers):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    other = auth_headers("oscar", UserRole.ORGANIZER)
    _tournament(client, org, "City Cup")
    resp = client.post("/api/tournaments", headers=org, json={"name": "city cup"})
    assert resp.status_code == 409 and resp.json()["detail"]["field"] == "name"
    assert client.post("/api/tournaments", headers=other, json={"name": "City Cup"}).status_code == 201
    bad = client.post("/api/tournaments", headers=org,
                      json={"name": "Backwards", "start_date": "2026-11-05", "end_date": "2026-11-01"})
    assert bad.status_code == 422


@pytest.mark.parametrize("role", [UserRole.GENERAL, UserRole.COACH, UserRole.BROADCASTER, UserRole.ADMIN])
def test_only_organizers_use_tournaments(client, auth_headers, role):
    """SEC-2: tournament functions only to Tournament Organizers."""
    headers = auth_headers("someone", role)
    assert client.get("/api/tournaments", headers=headers).status_code == 403
    assert client.post("/api/tournaments", headers=headers, json={"name": "X Open"}).status_code == 403


def test_another_organizers_tournament_is_not_found(client, auth_headers):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    other = auth_headers("oscar", UserRole.ORGANIZER)
    t = _tournament(client, org)
    assert client.get(f"/api/tournaments/{t['id']}", headers=other).status_code == 404
    assert client.get(f"/api/tournaments/{t['id']}/matches", headers=other).status_code == 404


def test_tournament_matches_by_round_with_search_and_filters(client, auth_headers):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    t = _tournament(client, org)
    for rnd, p1, st in (("final", "Ali", "completed"), ("r16", "Bilal", "queued"), ("qf", "Ali", "failed")):
        _match("olivia", tournament_id=t["id"], round=rnd, player1_name=p1, player2_name="Zia", status=st)
    url = f"/api/tournaments/{t['id']}/matches"
    rows = client.get(url, headers=org).json()
    assert [r["round"] for r in rows] == ["r16", "qf", "final"]  # first round to final (FR13.3)
    assert all(r["tournament_name"] == "Spring Open" for r in rows)
    assert [r["round"] for r in client.get(url, headers=org, params={"q": "ali"}).json()] == ["qf", "final"]
    assert [r["round"] for r in client.get(url, headers=org, params={"round": "qf"}).json()] == ["qf"]
    assert [r["round"] for r in client.get(url, headers=org, params={"status": "completed"}).json()] == ["final"]


def test_other_matches_lists_only_own_matches_without_tournament(client, auth_headers):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    auth_headers("gina")
    t = _tournament(client, org)
    _match("olivia", tournament_id=t["id"])
    loose = _match("olivia")
    _match("gina")
    assert [m["id"] for m in client.get("/api/tournaments/other/matches", headers=org).json()] == [loose]


# ---------------------------------------------------------------- My Matches / All Matches (FR5, FR6.8)


def test_admin_sees_all_matches_with_owner_or_only_own_with_mine(client, auth_headers):
    admin = auth_headers("root", UserRole.ADMIN)
    auth_headers("gina")
    mine, theirs = _match("root"), _match("gina")
    everything = client.get("/api/matches", headers=admin).json()
    assert {m["id"] for m in everything} == {mine, theirs}
    assert {m["owner_username"] for m in everything} == {"root", "gina"}
    assert [m["id"] for m in client.get("/api/matches", headers=admin, params={"mine": True}).json()] == [mine]


def test_regular_users_never_see_owner_names_or_others(client, auth_headers):
    gina = auth_headers("gina")
    auth_headers("other")
    own = _match("gina")
    _match("other")
    rows = client.get("/api/matches", headers=gina).json()
    assert [r["id"] for r in rows] == [own] and rows[0]["owner_username"] is None


def test_sort_oldest_first_and_queue_positions(client, auth_headers):
    gina = auth_headers("gina")
    first = _match("gina", status=MatchStatus.QUEUED.value)
    second = _match("gina", status=MatchStatus.QUEUED.value)
    with db_session.get_session_factory()() as s:
        s.add_all([Job(match_id=first, status=JobStatus.QUEUED.value),
                   Job(match_id=second, status=JobStatus.QUEUED.value)])
        s.commit()
    rows = client.get("/api/matches", headers=gina, params={"order": "oldest"}).json()
    assert [(r["id"], r["queue_position"]) for r in rows] == [(first, 1), (second, 2)]


# ---------------------------------------------------------------- account management (FR14.4)


def _login(client, username, password=TEST_PASSWORD):
    return client.post("/api/auth/login", json={"login": username, "password": password})


def test_admin_changes_account_type(client, auth_headers):
    admin = auth_headers("root", UserRole.ADMIN)
    auth_headers("gina")
    resp = client.post(f"/api/admin/users/{_uid('gina')}/role", headers=admin, json={"role": "organizer"})
    assert resp.status_code == 200 and resp.json()["role"] == "organizer"


def test_admin_cannot_change_own_type_or_leave_no_admin(client, auth_headers, make_user):
    admin = auth_headers("root", UserRole.ADMIN)
    me = _uid("root")
    assert client.post(f"/api/admin/users/{me}/role", headers=admin, json={"role": "general"}).status_code == 409
    assert client.post(f"/api/admin/users/{me}/deactivate", headers=admin).status_code == 409
    make_user("second", role=UserRole.ADMIN)
    second = _uid("second")
    # with two active admins one may demote the other; root is then the only one again
    assert client.post(f"/api/admin/users/{second}/role", headers=admin, json={"role": "coach"}).status_code == 200


def test_deactivated_user_cannot_sign_in_until_reactivated(client, auth_headers):
    admin = auth_headers("root", UserRole.ADMIN)
    auth_headers("gina")
    gid = _uid("gina")
    assert client.post(f"/api/admin/users/{gid}/deactivate", headers=admin).json()["status"] == "deactivated"
    assert _login(client, "gina").status_code in (401, 403)
    assert client.post(f"/api/admin/users/{gid}/deactivate", headers=admin).status_code == 409  # already
    assert client.post(f"/api/admin/users/{gid}/reactivate", headers=admin).json()["status"] == "active"
    assert _login(client, "gina").status_code == 200


def test_admin_resets_a_password(client, auth_headers):
    admin = auth_headers("root", UserRole.ADMIN)
    auth_headers("gina")
    url = f"/api/admin/users/{_uid('gina')}/reset_password"
    weak = client.post(url, headers=admin, json={"password": "short", "password_confirm": "short"})
    assert weak.status_code == 422
    ok = client.post(url, headers=admin, json={"password": "NewPass123", "password_confirm": "NewPass123"})
    assert ok.status_code == 200
    assert _login(client, "gina", "NewPass123").status_code == 200
    assert _login(client, "gina").status_code == 401


@pytest.mark.parametrize("path", ["role", "deactivate", "reactivate", "reset_password"])
def test_account_management_is_admin_only(client, auth_headers, path):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    auth_headers("gina")
    resp = client.post(f"/api/admin/users/{_uid('gina')}/{path}", headers=org,
                       json={"role": "admin", "password": "NewPass123", "password_confirm": "NewPass123"})
    assert resp.status_code == 403


# ---------------------------------------------------------------- publishing and public matches (FR15, FR3, FR4)


@pytest.fixture
def no_render(monkeypatch):
    calls = []
    monkeypatch.setattr(overlay, "popen_render", lambda s, m: calls.append(m) or 999)
    monkeypatch.setattr(overlay, "pid_alive", lambda pid: False)
    return calls


def test_publish_completed_admin_upload_then_unpublish(client, auth_headers, no_render):
    admin = auth_headers("root", UserRole.ADMIN)
    match_id = _match("root", player1_name="Alcaraz", player2_name="Sinner")
    resp = client.post(f"/api/admin/matches/{match_id}/publish", headers=admin)
    assert resp.status_code == 200 and resp.json()["publish_state"] == "published"
    public = client.get("/api/matches/public").json()
    assert [m["id"] for m in public] == [match_id] and public[0]["published_at"]
    assert client.get(f"/api/matches/public/{match_id}").status_code == 200  # no sign-in (FR3.5)
    client.post(f"/api/admin/matches/{match_id}/unpublish", headers=admin)
    assert client.get("/api/matches/public").json() == []
    assert client.get(f"/api/matches/public/{match_id}").status_code == 404  # gone at once (FR15.4)


def test_only_completed_admin_uploads_can_be_published(client, auth_headers, no_render):
    admin = auth_headers("root", UserRole.ADMIN)
    auth_headers("gina")
    users_match = _match("gina")
    running = _match("root", status=MatchStatus.PROCESSING.value)
    assert client.post(f"/api/admin/matches/{users_match}/publish", headers=admin).status_code == 409
    assert client.post(f"/api/admin/matches/{running}/publish", headers=admin).status_code == 409


def test_publishable_list_shows_states_and_filters(client, auth_headers, no_render):
    admin = auth_headers("root", UserRole.ADMIN)
    auth_headers("gina")
    ready = _match("root")
    busy = _match("root", status=MatchStatus.PROCESSING.value)
    _match("gina")  # never listed: not an administrator upload
    rows = client.get("/api/admin/publishable", headers=admin).json()
    assert {r["id"]: r["publish_state"] for r in rows} == {ready: "ready", busy: "processing"}
    only = client.get("/api/admin/publishable", headers=admin, params={"state": "ready"}).json()
    assert [r["id"] for r in only] == [ready]


def test_publishing_starts_the_overlay_when_tracks_exist(client, auth_headers, no_render, monkeypatch):
    admin = auth_headers("root", UserRole.ADMIN)
    match_id = _match("root")
    monkeypatch.setattr("app.api.routes.admin.can_render", lambda s, m: True)
    client.post(f"/api/admin/matches/{match_id}/publish", headers=admin)
    assert no_render == [match_id]


def test_public_overlay_needs_no_sign_in_but_only_for_published(client, auth_headers, no_render):
    admin = auth_headers("root", UserRole.ADMIN)
    settings = client.app.state.settings
    private, public = _match("root"), _match("root")
    for match_id in (private, public):
        path = overlay_path(settings.data_dir, match_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"0123456789")
    client.post(f"/api/admin/matches/{public}/publish", headers=admin)
    resp = client.get(f"/api/matches/public/{public}/overlay", headers={"Range": "bytes=0-3"})
    assert resp.status_code == 206 and resp.content == b"0123"
    assert client.get(f"/api/matches/public/{private}/overlay").status_code == 404
    assert client.get(f"/api/matches/public/{public}/overlay/status").json()["can_render"] is False


def test_public_list_sorts_by_publish_date(client, auth_headers):
    auth_headers("root", UserRole.ADMIN)
    old, new = _match("root", title="old"), _match("root", title="new")
    now = datetime.now(timezone.utc)
    with db_session.get_session_factory()() as s:
        for mid, when in ((old, now - timedelta(days=2)), (new, now)):
            m = s.get(Match, mid)
            m.visibility, m.published_at = Visibility.PUBLIC.value, when
        s.commit()
    assert [m["title"] for m in client.get("/api/matches/public").json()] == ["new", "old"]
    assert [m["title"] for m in client.get("/api/matches/public", params={"order": "oldest"}).json()] == ["old", "new"]


def test_tournament_row_keeps_its_venue(client, auth_headers):
    org = auth_headers("olivia", UserRole.ORGANIZER)
    _tournament(client, org, venue="  ")  # blank venue stored as none
    with db_session.get_session_factory()() as s:
        assert s.scalars(select(Tournament.venue)).one() is None
