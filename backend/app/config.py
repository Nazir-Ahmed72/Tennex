"""Application settings, read from environment variables and the .env file.

All configuration lives here so that no other module reads os.environ directly.
Relative paths in .env are resolved against the repository root, so the app
behaves the same no matter which folder it is started from.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from dotenv import load_dotenv

# backend/app/config.py -> parents[2] is the repository root.
REPO_ROOT = Path(__file__).resolve().parents[2]

VALID_DEVICES = ("auto", "cpu", "cuda")
VALID_TTS_ENGINES = ("coqui", "elevenlabs")
# SEC-6: a session ends after 30 minutes without activity; the client renews its token while active.
DEFAULT_JWT_EXPIRE_MINUTES = 30
# Python of the vision environment; the API starts scripts/worker.py with it (refinement 1).
DEFAULT_VISION_PYTHON = ".venv-vision/Scripts/python.exe"
# Where new matches are processed (docs/processing.md):
#   local  this PC runs scripts/worker.py (default)
#   colab  the job is sent to Google Colab through the Drive exchange folder (EXCHANGE_DIR)
PROCESSING_MODES = ("local", "colab")


@dataclass(frozen=True)
class Settings:
    database_url: str
    data_dir: Path
    models_dir: Path
    log_dir: Path
    log_level: str
    device: str
    cors_origins: tuple[str, ...]
    jwt_secret: str
    jwt_expire_minutes: int
    vision_python: Path
    processing_mode: str  # "local" or "colab"
    exchange_dir: Path | None  # the synced Google Drive folder used in colab mode; None = not set up
    anthropic_api_key: str
    anthropic_commentary_model: str
    anthropic_report_model: str
    groq_api_key: str
    groq_model: str
    tts_engine: str
    elevenlabs_api_key: str
    elevenlabs_voice_id: str


def _resolve_path(value: str, root: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (root / path).resolve()


def _resolve_sqlite_url(url: str, root: Path) -> str:
    """Make a relative SQLite path absolute.

    SQLite would otherwise create the file relative to the current working
    directory, which gives a different database depending on where uvicorn,
    pytest or alembic was started.
    """
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return url
    db_path = url[len(prefix):]
    if db_path in ("", ":memory:") or Path(db_path).is_absolute():
        return url
    return prefix + (root / db_path).resolve().as_posix()


def load_settings(env: Mapping[str, str] | None = None, root: Path = REPO_ROOT) -> Settings:
    """Build a Settings object.

    Pass ``env`` to build settings from a plain dict (used by tests). When it is
    None, the .env file is loaded into the process environment first; values
    already set in the real environment win over the file.
    """
    if env is None:
        load_dotenv(root / ".env", override=False)
        env = os.environ

    def get(name: str, default: str = "") -> str:
        return env.get(name, default).strip()

    device = get("DEVICE", "auto").lower()
    if device not in VALID_DEVICES:
        raise ValueError(f"DEVICE must be one of {VALID_DEVICES}, got {device!r}")

    tts_engine = get("TTS_ENGINE", "coqui").lower()
    if tts_engine not in VALID_TTS_ENGINES:
        raise ValueError(f"TTS_ENGINE must be one of {VALID_TTS_ENGINES}, got {tts_engine!r}")

    expire_text = get("JWT_EXPIRE_MINUTES", str(DEFAULT_JWT_EXPIRE_MINUTES))
    if not expire_text.isdigit() or int(expire_text) <= 0:
        raise ValueError(f"JWT_EXPIRE_MINUTES must be a positive whole number, got {expire_text!r}")

    origins = tuple(o.strip() for o in get("CORS_ORIGINS", "http://localhost:5173").split(",") if o.strip())

    processing_mode = get("PROCESSING_MODE", "local").lower()
    if processing_mode not in PROCESSING_MODES:
        raise ValueError(f"PROCESSING_MODE must be one of {PROCESSING_MODES}, got {processing_mode!r}")
    exchange_text = get("EXCHANGE_DIR")
    if processing_mode == "colab" and not exchange_text:
        raise ValueError("PROCESSING_MODE=colab needs EXCHANGE_DIR (the synced Drive folder, see docs/processing.md)")

    return Settings(
        database_url=_resolve_sqlite_url(get("DATABASE_URL", "sqlite:///data/tennex.db"), root),
        data_dir=_resolve_path(get("DATA_DIR", "data"), root),
        models_dir=_resolve_path(get("MODELS_DIR", "models"), root),
        log_dir=_resolve_path(get("LOG_DIR", "logs"), root),
        log_level=get("LOG_LEVEL", "INFO").upper(),
        device=device,
        cors_origins=origins,
        # Empty is allowed here so the CLI pipeline runs without it; the API refuses to start
        # without a strong secret (app.security.check_jwt_secret).
        jwt_secret=get("JWT_SECRET"),
        jwt_expire_minutes=int(expire_text),
        vision_python=_resolve_path(get("VISION_PYTHON", DEFAULT_VISION_PYTHON), root),
        processing_mode=processing_mode,
        exchange_dir=_resolve_path(exchange_text, root) if exchange_text else None,
        anthropic_api_key=get("ANTHROPIC_API_KEY"),
        anthropic_commentary_model=get("ANTHROPIC_COMMENTARY_MODEL"),
        anthropic_report_model=get("ANTHROPIC_REPORT_MODEL"),
        groq_api_key=get("GROQ_API_KEY"),
        groq_model=get("GROQ_MODEL"),
        tts_engine=tts_engine,
        elevenlabs_api_key=get("ELEVENLABS_API_KEY"),
        elevenlabs_voice_id=get("ELEVENLABS_VOICE_ID"),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """The settings used by the running app (loaded once)."""
    return load_settings()
