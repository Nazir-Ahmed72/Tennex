"""Password hashing, tokens, JWT settings and the app factory's start-up checks."""

import subprocess
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app import security
from app.config import load_settings
from app.security import (
    TokenError,
    check_jwt_secret,
    create_access_token,
    decode_access_token,
    hash_password,
    verify_password,
)

SECRET = "s" * 40
BACKEND_DIR = Path(__file__).resolve().parents[1]


def test_hash_is_salted_bcrypt_and_verifies(fast_bcrypt):
    h1, h2 = hash_password("secret123"), hash_password("secret123")
    assert h1 != h2 and h1.startswith("$2b$") and "secret123" not in h1
    assert verify_password("secret123", h1)
    assert not verify_password("secret124", h1)


def test_verify_unknown_user_and_garbage_hash_are_false():
    assert verify_password("anything", None) is False
    assert verify_password("anything", "not-a-hash") is False


def test_token_round_trip():
    token = create_access_token(7, "coach", SECRET, 30)
    assert decode_access_token(token, SECRET) == 7


def test_expired_token_is_refused():
    old = datetime.now(timezone.utc) - timedelta(minutes=31)
    token = create_access_token(7, "coach", SECRET, 30, now=old)
    with pytest.raises(TokenError):
        decode_access_token(token, SECRET)


@pytest.mark.parametrize("token", ["", "abc.def.ghi", create_access_token(7, "coach", "o" * 40, 30)])
def test_malformed_or_foreign_token_is_refused(token):
    with pytest.raises(TokenError):
        decode_access_token(token, SECRET)


@pytest.mark.parametrize("secret", ["", "short"])
def test_weak_jwt_secret_refused(secret):
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        check_jwt_secret(secret)


def test_create_app_refuses_missing_secret(tmp_path: Path):
    from app.main import create_app

    settings = load_settings(env={"DATABASE_URL": f"sqlite:///{(tmp_path / 't.db').as_posix()}"}, root=tmp_path)
    with pytest.raises(RuntimeError, match="JWT_SECRET"):
        create_app(settings)


def test_jwt_settings_defaults_and_validation(tmp_path: Path):
    s = load_settings(env={}, root=tmp_path)
    assert (s.jwt_secret, s.jwt_expire_minutes) == ("", 30)
    assert load_settings(env={"JWT_EXPIRE_MINUTES": "45"}, root=tmp_path).jwt_expire_minutes == 45
    for bad in ("0", "-5", "abc"):
        with pytest.raises(ValueError, match="JWT_EXPIRE_MINUTES"):
            load_settings(env={"JWT_EXPIRE_MINUTES": bad}, root=tmp_path)


def test_api_never_imports_model_libraries():
    """Refinement 1: the web process must not load torch, ultralytics or catboost."""
    code = (
        "import sys, app.main, app.api.deps, app.accounts, app.importer\n"
        "app.main.create_app  # noqa\n"
        "forbidden = ('torch', 'ultralytics', 'catboost', 'scenedetect', 'app.worker', 'app.pipeline.orchestrator',\n"
        "             'app.colab_worker',\n"
        "             'app.pipeline.vision', 'app.pipeline.ball', 'app.pipeline.players', 'app.pipeline.court')\n"
        "print(','.join(m for m in forbidden if m in sys.modules))"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=BACKEND_DIR, capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_bcrypt_rounds_constant_is_production_strength():
    assert security.BCRYPT_ROUNDS >= 12
