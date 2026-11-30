"""Role and ownership rules for every Phase 2 endpoint (SEC-1, SEC-2, FR14, FR22.6-FR22.8, FR22.11)."""

import pytest
from sqlalchemy import select

from app.db import session as db_session
from app.db.models import Match, User, UserRole, UserStatus

NON_ADMIN_ROLES = [UserRole.GENERAL, UserRole.COACH, UserRole.BROADCASTER, UserRole.ORGANIZER]
ALL_ROLES = [*NON_ADMIN_ROLES, UserRole.ADMIN]


def _add_match(owner_id: int | None, title: str = "m") -> int:
    with db_session.get_session_factory()() as s:
        match = Match(title=title, owner_id=owner_id)
        s.add(match)
        s.commit()
        return match.id


def _user_id(username: str) -> int:
    with db_session.get_session_factory()() as s:
        return s.scalars(select(User.id).where(User.username == username)).one()


# ---------------------------------------------------------------- admin endpoints


ADMIN_CALLS = [
    ("get", "/api/admin/users"),
    ("post", "/api/admin/users/1/approve"),
    ("post", "/api/admin/users/1/reject"),
]


@pytest.mark.parametrize("role", NON_ADMIN_ROLES)
@pytest.mark.parametrize("method,path", ADMIN_CALLS)
def test_admin_endpoints_refuse_other_roles(client, auth_headers, role, method, path):
    resp = getattr(client, method)(path, headers=auth_headers("someone", role))
    assert resp.status_code == 403
    assert resp.json()["detail"]["message"] == "You don't have permission to view this page"


@pytest.mark.parametrize("method,path", ADMIN_CALLS)
def test_admin_endpoints_need_sign_in(client, method, path):
    assert getattr(client, method)(path).status_code == 401


def test_admin_lists_pending_oldest_first_and_filters(client, auth_headers, make_user):
    admin = auth_headers("root", UserRole.ADMIN)
    make_user("p1", role=UserRole.COACH, status=UserStatus.PENDING)
    make_user("p2", role=UserRole.ORGANIZER, status=UserStatus.PENDING)
    make_user("act", status=UserStatus.ACTIVE)

    pending = client.get("/api/admin/users", params={"status": "pending"}, headers=admin).json()
    assert [u["username"] for u in pending] == ["p1", "p2"]
    assert {"organisation", "created_at", "role", "email", "full_name"} <= set(pending[0])

    both = client.get("/api/admin/users", params={"status": "pending", "role": "organizer"}, headers=admin)
    assert [u["username"] for u in both.json()] == ["p2"]
    search = client.get("/api/admin/users", params={"q": "P1@EXAMPLE"}, headers=admin)
    assert [u["username"] for u in search.json()] == ["p1"]
    assert len(client.get("/api/admin/users", headers=admin).json()) == 4  # root, p1, p2, act
    assert client.get("/api/admin/users", params={"status": "bogus"}, headers=admin).status_code == 422


def test_approve_lets_user_sign_in(client, auth_headers, make_user):
    admin = auth_headers("root", UserRole.ADMIN)
    make_user("newbie", status=UserStatus.PENDING)
    uid = _user_id("newbie")
    assert client.post("/api/auth/login", json={"login": "newbie", "password": "secret123"}).status_code == 403

    resp = client.post(f"/api/admin/users/{uid}/approve", headers=admin)
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "active" and body["approved_by"] == _user_id("root") and body["approved_at"]
    assert client.post("/api/auth/login", json={"login": "newbie", "password": "secret123"}).status_code == 200


def test_reject_keeps_user_out(client, auth_headers, make_user):
    admin = auth_headers("root", UserRole.ADMIN)
    make_user("spam", status=UserStatus.PENDING)
    uid = _user_id("spam")
    resp = client.post(f"/api/admin/users/{uid}/reject", headers=admin)
    assert resp.status_code == 200 and resp.json()["status"] == "rejected" and resp.json()["rejected_at"]
    login = client.post("/api/auth/login", json={"login": "spam", "password": "secret123"})
    assert login.json()["detail"]["code"] == "account_rejected"


@pytest.mark.parametrize("action", ["approve", "reject"])
def test_only_pending_can_be_decided(client, auth_headers, make_user, action):
    admin = auth_headers("root", UserRole.ADMIN)
    make_user("done", status=UserStatus.ACTIVE)
    resp = client.post(f"/api/admin/users/{_user_id('done')}/{action}", headers=admin)
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "not_pending"
    assert client.post(f"/api/admin/users/999/{action}", headers=admin).status_code == 404


def test_signup_then_approval_end_to_end(client, auth_headers):
    signup = dict(full_name="Zara", email="zara@example.com", username="zara", password="court2026",
                  password_confirm="court2026", role="broadcaster")
    uid = client.post("/api/auth/register", json=signup).json()["user"]["id"]
    pending = client.post("/api/auth/login", json={"login": "zara", "password": "court2026"})
    assert pending.json()["detail"]["code"] == "account_pending"
    client.post(f"/api/admin/users/{uid}/approve", headers=auth_headers("root", UserRole.ADMIN))
    assert client.post("/api/auth/login", json={"login": "zara", "password": "court2026"}).status_code == 200


# ---------------------------------------------------------------- match ownership


@pytest.mark.parametrize("role", NON_ADMIN_ROLES)
def test_owner_of_every_role_sees_own_match(client, auth_headers, role):
    headers = auth_headers("owner", role)
    mid = _add_match(_user_id("owner"), "mine")
    resp = client.get(f"/api/matches/{mid}", headers=headers)
    assert resp.status_code == 200 and resp.json()["title"] == "mine"
    assert resp.json()["visibility"] == "private"


@pytest.mark.parametrize("role", NON_ADMIN_ROLES)
def test_other_users_match_looks_missing(client, auth_headers, make_user, role):
    owner = make_user("owner")
    mid = _add_match(owner.id)
    resp = client.get(f"/api/matches/{mid}", headers=auth_headers("intruder", role))
    missing = client.get("/api/matches/9999", headers=auth_headers("intruder2", role))
    assert resp.status_code == missing.status_code == 404
    assert resp.json() == missing.json()


def test_admin_sees_any_match(client, auth_headers, make_user):
    owner = make_user("owner")
    mid = _add_match(owner.id)
    assert client.get(f"/api/matches/{mid}", headers=auth_headers("root", UserRole.ADMIN)).status_code == 200


def test_match_without_owner_only_for_admin(client, auth_headers):
    mid = _add_match(None)
    assert client.get(f"/api/matches/{mid}", headers=auth_headers("u", UserRole.GENERAL)).status_code == 404
    assert client.get(f"/api/matches/{mid}", headers=auth_headers("root", UserRole.ADMIN)).status_code == 200


def test_match_needs_sign_in(client, make_user):
    mid = _add_match(make_user("owner").id)
    assert client.get(f"/api/matches/{mid}").status_code == 401


@pytest.mark.parametrize("role", ALL_ROLES)
def test_me_works_for_every_role(client, auth_headers, role):
    resp = client.get("/api/auth/me", headers=auth_headers("x", role))
    assert resp.status_code == 200 and resp.json()["role"] == role.value
