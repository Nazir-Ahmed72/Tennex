"""First administrator from the command line (FR22.14)."""

import importlib.util
from pathlib import Path

import pytest

from app.accounts import AccountError, create_first_admin
from app.db import session as db_session
from app.db.migrate import upgrade_to_head
from app.db.models import User

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "create_admin.py"


@pytest.fixture
def db(db_url, fast_bcrypt):
    upgrade_to_head(db_url)
    with db_session.get_session_factory()() as s:
        yield s


def test_creates_active_admin(db):
    admin = create_first_admin(db, "Boss@Example.com", "Boss", "The Boss", "admin2026")
    assert (admin.role, admin.status, admin.email, admin.username) == ("admin", "active", "boss@example.com", "boss")
    assert admin.approved_at is not None and admin.password_hash.startswith("$2b$")


def test_refuses_second_admin(db):
    create_first_admin(db, "a@example.com", "admin", "A", "admin2026")
    with pytest.raises(AccountError, match="already exists"):
        create_first_admin(db, "b@example.com", "admin2", "B", "admin2026")


def test_applies_signup_rules(db):
    with pytest.raises(AccountError, match="password"):
        create_first_admin(db, "a@example.com", "admin", "A", "short")
    with pytest.raises(AccountError, match="email"):
        create_first_admin(db, "nope", "admin", "A", "admin2026")


def test_refuses_taken_username(db):
    db.add(User(email="x@example.com", username="admin", password_hash="h", full_name="X"))
    db.commit()
    with pytest.raises(AccountError, match="already registered"):
        create_first_admin(db, "a@example.com", "admin", "A", "admin2026")


def test_script_reads_password_from_env(db_url, fast_bcrypt, monkeypatch, capsys):
    monkeypatch.setenv("TENNEX_ADMIN_PASSWORD", "admin2026")
    spec = importlib.util.spec_from_file_location("create_admin_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "get_settings", lambda: type("S", (), {"database_url": db_url})())

    assert module.main(["--email", "root@example.com", "--username", "root", "--full-name", "Root"]) == 0
    assert "Administrator created" in capsys.readouterr().out
    assert module.main(["--email", "r2@example.com", "--username", "r2", "--full-name", "R2"]) == 1
    assert "already exists" in capsys.readouterr().err
