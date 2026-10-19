"""Shared test fixtures. Every test uses a temporary folder and database, never data/."""

from pathlib import Path

import pytest

from app.config import Settings, load_settings
from app.db import session as db_session


@pytest.fixture
def tmp_settings(tmp_path: Path) -> Settings:
    return load_settings(
        env={
            "DATABASE_URL": f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
            "DATA_DIR": str(tmp_path / "data"),
            "MODELS_DIR": str(tmp_path / "models"),
            "LOG_DIR": str(tmp_path / "logs"),
        },
        root=tmp_path,
    )


@pytest.fixture
def db_url(tmp_settings: Settings):
    """Point the global engine at a fresh temporary database, and dispose it afterwards."""
    db_session.init_db(tmp_settings.database_url)
    yield tmp_settings.database_url
    db_session.get_engine().dispose()
    db_session._engine = None
    db_session._session_factory = None
