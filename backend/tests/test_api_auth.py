"""Sign-up, sign-in, /me, /refresh and /health (FR1, FR2, FR22.1-FR22.5, SEC-3..SEC-6)."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.routes.auth import LOCKOUT_MINUTES, MAX_FAILED_LOGINS
from app.db import session as db_session
from app.db.models import User, UserRole, UserStatus
from app.security import create_access_token
from tests.conftest import TEST_JWT_SECRET, TEST_PASSWORD


def _signup(**overrides) -> dict:
    body = dict(
        full_name="Ali Khan",
        email="Ali@Example.com",
        username="AliK",
        password="tennis123",
        password_confirm="tennis123",
        organisation="Campus Club",
        role="coach",
    )
    return body | overrides


def _db_user(username: str) -> User:
    with db_session.get_session_factory()() as s:
        return s.scalars(select(User).where(User.username == username)).one()


# ---------------------------------------------------------------- health


def test_health_ok(client):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "database": True}


def test_health_503_when_database_down(client, monkeypatch):
    monkeypatch.setattr("app.api.routes.health.check_connection", lambda: False)
    resp = client.get("/api/health")
    assert resp.status_code == 503 and resp.json()["database"] is False


# ---------------------------------------------------------------- register


def test_register_creates_pending_account_with_hash(client):
    resp = client.post("/api/auth/register", json=_signup())
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["user"]["status"] == "pending" and body["user"]["role"] == "coach"
    assert body["user"]["email"] == "ali@example.com" and body["user"]["username"] == "alik"
    assert "administrator" in body["message"]
    assert "password" not in str(body["user"]).lower()
    stored = _db_user("alik")
    assert stored.password_hash.startswith("$2b$") and "tennis123" not in stored.password_hash


def test_register_refuses_admin_role(client):
    resp = client.post("/api/auth/register", json=_signup(role="admin"))
    assert resp.status_code == 422


@pytest.mark.parametrize(
    "overrides,field",
    [
        ({"password": "short1", "password_confirm": "short1"}, "password"),
        ({"password": "lettersonly", "password_confirm": "lettersonly"}, "password"),
        ({"password": "12345678", "password_confirm": "12345678"}, "password"),
        ({"password_confirm": "different1"}, None),
        ({"email": "not-an-email"}, "email"),
        ({"username": "a b"}, "username"),
        ({"username": "ab"}, "username"),
        ({"full_name": ""}, "full_name"),
    ],
)
def test_register_validation_names_the_field(client, overrides, field):
    resp = client.post("/api/auth/register", json=_signup(**overrides))
    assert resp.status_code == 422
    if field:
        assert any(field in err["loc"] for err in resp.json()["detail"])


def test_register_refuses_unknown_fields(client):
    assert client.post("/api/auth/register", json=_signup(status="active")).status_code == 422


@pytest.mark.parametrize("field,value", [("email", "ALI@example.com"), ("username", "ALIK")])
def test_register_duplicate_is_case_insensitive(client, field, value):
    assert client.post("/api/auth/register", json=_signup()).status_code == 201
    other = _signup(email="other@example.com", username="other") | {field: value}
    resp = client.post("/api/auth/register", json=other)
    assert resp.status_code == 409
    assert resp.json()["detail"]["field"] == field


# ---------------------------------------------------------------- login


@pytest.mark.parametrize("login", ["bob", "BOB", "bob@example.com", "Bob@Example.com"])
def test_login_with_username_or_email(client, make_user, login):
    make_user("bob", role=UserRole.BROADCASTER)
    resp = client.post("/api/auth/login", json={"login": login, "password": TEST_PASSWORD})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["token_type"] == "bearer" and body["expires_in"] == 30 * 60
    assert body["user"]["role"] == "broadcaster"


def test_wrong_password_and_unknown_user_give_same_generic_error(client, make_user):
    make_user("bob")
    wrong = client.post("/api/auth/login", json={"login": "bob", "password": "nope12345"})
    unknown = client.post("/api/auth/login", json={"login": "nobody", "password": "nope12345"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()
    assert wrong.json()["detail"]["message"] == "Incorrect username or password"


@pytest.mark.parametrize(
    "status,code,text",
    [
        (UserStatus.PENDING, "account_pending", "awaiting administrator approval"),
        (UserStatus.REJECTED, "account_rejected", "not active"),
        (UserStatus.DEACTIVATED, "account_deactivated", "not active"),
    ],
)
def test_inactive_accounts_cannot_sign_in(client, make_user, status, code, text):
    make_user("carl", status=status)
    resp = client.post("/api/auth/login", json={"login": "carl", "password": TEST_PASSWORD})
    assert resp.status_code == 403
    assert resp.json()["detail"]["code"] == code and text in resp.json()["detail"]["message"]


def test_inactive_status_not_revealed_with_wrong_password(client, make_user):
    make_user("carl", status=UserStatus.PENDING)
    resp = client.post("/api/auth/login", json={"login": "carl", "password": "wrong1234"})
    assert resp.status_code == 401 and resp.json()["detail"]["code"] == "bad_credentials"


def test_lockout_after_five_failures_then_unlock(client, make_user):
    make_user("dan")
    for _ in range(MAX_FAILED_LOGINS - 1):
        assert client.post("/api/auth/login", json={"login": "dan", "password": "bad12345"}).status_code == 401
    fifth = client.post("/api/auth/login", json={"login": "dan", "password": "bad12345"})
    assert fifth.status_code == 403 and fifth.json()["detail"]["code"] == "account_locked"
    # Even the right password is refused while locked.
    locked = client.post("/api/auth/login", json={"login": "dan", "password": TEST_PASSWORD})
    assert locked.json()["detail"]["code"] == "account_locked"

    with db_session.get_session_factory()() as s:  # let the lock run out
        user = s.scalars(select(User).where(User.username == "dan")).one()
        assert user.locked_until is not None
        user.locked_until = datetime.now(timezone.utc) - timedelta(seconds=1)
        s.commit()
    assert client.post("/api/auth/login", json={"login": "dan", "password": TEST_PASSWORD}).status_code == 200
    assert _db_user("dan").failed_login_count == 0 and _db_user("dan").locked_until is None


def test_success_resets_failure_count(client, make_user):
    make_user("eve")
    for _ in range(MAX_FAILED_LOGINS - 1):
        client.post("/api/auth/login", json={"login": "eve", "password": "bad12345"})
    assert client.post("/api/auth/login", json={"login": "eve", "password": TEST_PASSWORD}).status_code == 200
    # Four more failures must not lock: the count started again from zero.
    for _ in range(MAX_FAILED_LOGINS - 1):
        assert client.post("/api/auth/login", json={"login": "eve", "password": "bad12345"}).status_code == 401
    assert LOCKOUT_MINUTES == 15


# ---------------------------------------------------------------- me / refresh / tokens


def test_me_returns_signed_in_user(client, auth_headers):
    resp = client.get("/api/auth/me", headers=auth_headers("fay", UserRole.ORGANIZER))
    assert resp.status_code == 200
    assert resp.json()["username"] == "fay" and resp.json()["role"] == "organizer"


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer garbage"}, {"Authorization": "Basic abc"}])
def test_me_requires_valid_token(client, headers):
    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 401
    assert resp.headers["www-authenticate"] == "Bearer"


def test_expired_token_refused(client, make_user):
    user = make_user("gus")
    token = create_access_token(user.id, user.role, TEST_JWT_SECRET, 30,
                                now=datetime.now(timezone.utc) - timedelta(minutes=31))
    resp = client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
    assert resp.status_code == 401 and resp.json()["detail"]["code"] == "session_expired"


def test_deactivated_user_loses_access_with_valid_token(client, auth_headers):
    headers = auth_headers("hal")
    with db_session.get_session_factory()() as s:
        s.scalars(select(User).where(User.username == "hal")).one().status = UserStatus.DEACTIVATED.value
        s.commit()
    resp = client.get("/api/auth/me", headers=headers)
    assert resp.status_code == 401 and resp.json()["detail"]["code"] == "account_inactive"


def test_refresh_issues_new_token(client, auth_headers):
    resp = client.post("/api/auth/refresh", headers=auth_headers("ian"))
    assert resp.status_code == 200
    new = {"Authorization": f"Bearer {resp.json()['access_token']}"}
    assert client.get("/api/auth/me", headers=new).json()["username"] == "ian"


def test_cors_allows_configured_origin(client):
    resp = client.options(
        "/api/auth/login",
        headers={"Origin": "http://localhost:5173", "Access-Control-Request-Method": "POST"},
    )
    assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"
