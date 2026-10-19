from pathlib import Path

import pytest

from app import storage
from app.pipeline import device


def test_track_and_manifest_paths(tmp_path: Path):
    assert storage.track_path(tmp_path, 7, "ball") == tmp_path / "tracks" / "7" / "ball.parquet"
    assert storage.manifest_path(tmp_path, 7) == tmp_path / "tracks" / "7" / "manifest.json"
    chunk = storage.chunk_path(tmp_path, 7, "court", 12)
    assert chunk == tmp_path / "tracks" / "7" / "chunks" / "court" / "00012.parquet"


def test_create_dir_flags(tmp_path: Path):
    storage.track_path(tmp_path, 3, "players", create_dir=True)
    assert (tmp_path / "tracks" / "3").is_dir()
    storage.chunk_path(tmp_path, 3, "ball", 0, create_dir=True)
    assert (tmp_path / "tracks" / "3" / "chunks" / "ball").is_dir()


@pytest.mark.parametrize(
    "call",
    [
        lambda p: storage.track_path(p, 1, "racket"),
        lambda p: storage.match_dir(p, "secret", 1),
        lambda p: storage.match_dir(p, "raw", 0),
        lambda p: storage.chunk_path(p, 1, "ball", -1),
    ],
)
def test_bad_arguments_raise(tmp_path: Path, call):
    with pytest.raises(ValueError):
        call(tmp_path)


def test_delete_match_files(tmp_path: Path):
    for area in storage.AREAS:
        d = storage.match_dir(tmp_path, area, 5, create=True)
        (d / "f.txt").write_text("x")
    keep = storage.match_dir(tmp_path, "raw", 6, create=True)
    storage.delete_match_files(tmp_path, 5)
    assert not any(storage.match_dir(tmp_path, a, 5).exists() for a in storage.AREAS)
    assert keep.exists()


@pytest.mark.parametrize(
    "preference,has_cuda,expected",
    [
        ("auto", True, "cuda"),
        ("auto", False, "cpu"),
        ("cpu", True, "cpu"),
        ("cuda", True, "cuda"),
        ("cuda", False, "cpu"),  # falls back instead of crashing
        ("AUTO", False, "cpu"),
    ],
)
def test_get_device(monkeypatch, preference, has_cuda, expected):
    monkeypatch.setattr(device, "cuda_available", lambda: has_cuda)
    assert device.get_device(preference) == expected


def test_get_device_rejects_unknown():
    with pytest.raises(ValueError):
        device.get_device("tpu")


def test_cuda_available_without_torch_is_false_or_bool():
    # torch is not installed in Module 0; the function must still answer.
    assert isinstance(device.cuda_available(), bool)
