"""Shared test fixtures. Every test uses a temporary folder and database, never data/."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import security
from app.config import Settings, load_settings
from app.db import session as db_session
from app.db.models import User, UserRole, UserStatus

TEST_JWT_SECRET = "test-secret-" + "x" * 40
TEST_PASSWORD = "secret123"


@pytest.fixture
def tmp_settings(tmp_path: Path) -> Settings:
    return load_settings(
        env={
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
            "DATA_DIR": str(tmp_path / "data"),
            "MODELS_DIR": str(tmp_path / "models"),
            "LOG_DIR": str(tmp_path / "logs"),
            "JWT_SECRET": TEST_JWT_SECRET,
        },
        root=tmp_path,
    )


def _reset_engine() -> None:
    db_session.get_engine().dispose()
    db_session._engine = None
    db_session._session_factory = None


@pytest.fixture
def db_url(tmp_settings: Settings):
    """Point the global engine at a fresh temporary database, and dispose it afterwards."""
    db_session.init_db(tmp_settings.database_url)
    yield tmp_settings.database_url
    _reset_engine()


@pytest.fixture
def fast_bcrypt(monkeypatch: pytest.MonkeyPatch) -> None:
    """The minimum bcrypt cost keeps the API tests fast; production uses BCRYPT_ROUNDS."""
    monkeypatch.setattr(security, "BCRYPT_ROUNDS", 4)


@pytest.fixture
def client(tmp_settings: Settings, fast_bcrypt) -> Iterator[TestClient]:
    """The real app on a temporary database; entering the client runs the start-up migrations."""
    from app.main import create_app

    with TestClient(create_app(tmp_settings)) as test_client:
        yield test_client
    _reset_engine()


@pytest.fixture
def make_user(client: TestClient) -> Callable[..., User]:
    """Insert an account directly (bypassing sign-up), e.g. make_user("bob", role=UserRole.ADMIN)."""

    def _make(username: str, role: UserRole = UserRole.GENERAL, status: UserStatus = UserStatus.ACTIVE,
              password: str = TEST_PASSWORD) -> User:
        with db_session.get_session_factory()() as s:
            user = User(email=f"{username}@example.com", username=username, full_name=username.title(),
                        password_hash=security.hash_password(password), role=role.value, status=status.value)
            s.add(user)
            s.commit()
            return user

    return _make


@pytest.fixture
def auth_headers(client: TestClient, make_user) -> Callable[..., dict[str, str]]:
    """Create an active account with the role and return its Authorization header."""

    def _headers(username: str, role: UserRole = UserRole.GENERAL) -> dict[str, str]:
        make_user(username, role=role)
        resp = client.post("/api/auth/login", json={"login": username, "password": TEST_PASSWORD})
        assert resp.status_code == 200, resp.text
        return {"Authorization": f"Bearer {resp.json()['access_token']}"}

    return _headers
