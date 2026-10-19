import logging
from pathlib import Path

import pytest

from app.config import load_settings
from app.logging_config import LOG_FILE_NAME, setup_logging


def test_defaults_resolve_against_root(tmp_path: Path):
    s = load_settings(env={}, root=tmp_path)
    assert s.database_url == "sqlite:///" + (tmp_path / "data" / "tennex.db").resolve().as_posix()
    assert s.data_dir == (tmp_path / "data").resolve()
    assert s.device == "auto"
    assert s.log_level == "INFO"
    assert s.anthropic_api_key == ""


def test_values_from_env(tmp_path: Path):
    s = load_settings(
        env={
            "DEVICE": "CPU",
            "LOG_LEVEL": "debug",
            "CORS_ORIGINS": "http://a:1, http://b:2 ,",
            "ANTHROPIC_COMMENTARY_MODEL": "some-model",
            "TTS_ENGINE": "elevenlabs",
        },
        root=tmp_path,
    )
    assert s.device == "cpu"
    assert s.log_level == "DEBUG"
    assert s.cors_origins == ("http://a:1", "http://b:2")
    assert s.anthropic_commentary_model == "some-model"
    assert s.tts_engine == "elevenlabs"


def test_absolute_paths_and_non_sqlite_urls_are_kept(tmp_path: Path):
    url = "postgresql+psycopg://u:p@localhost:5432/tennex"
    s = load_settings(env={"DATABASE_URL": url, "DATA_DIR": str(tmp_path / "x")}, root=Path("C:/elsewhere"))
    assert s.database_url == url
    assert s.data_dir == tmp_path / "x"


def test_memory_sqlite_url_unchanged(tmp_path: Path):
    assert load_settings(env={"DATABASE_URL": "sqlite:///:memory:"}, root=tmp_path).database_url == "sqlite:///:memory:"


@pytest.mark.parametrize("name,value", [("DEVICE", "tpu"), ("TTS_ENGINE", "robot")])
def test_invalid_choices_raise(tmp_path: Path, name: str, value: str):
    with pytest.raises(ValueError, match=name):
        load_settings(env={name: value}, root=tmp_path)


def test_setup_logging_writes_file_and_is_idempotent(tmp_path: Path):
    setup_logging("INFO", tmp_path)
    setup_logging("INFO", tmp_path)  # second call must not add duplicate handlers
    tagged = [h for h in logging.getLogger().handlers if getattr(h, "_tennex_handler", False)]
    assert len(tagged) == 2  # console + file

    logging.getLogger("tennex.test").info("hello log file")
    for h in tagged:
        h.flush()
    assert "hello log file" in (tmp_path / LOG_FILE_NAME).read_text(encoding="utf-8")

    setup_logging("INFO", None)  # release the file handle so tmp_path can be removed on Windows
