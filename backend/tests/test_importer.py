"""Importing a data/tracks folder processed on Colab (refinement 1)."""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import select

from app.contracts.common import utcnow
from app.contracts.events import Event
from app.contracts.manifest import StageManifest, StageName, StageStatus, load_manifest, save_manifest
from app.contracts.tracks import write_track
from app.db import session as db_session
from app.db.migrate import upgrade_to_head
from app.db.models import EventRow, GameStateRow, Job, Match, MatchStatus
from app.importer import IMPORTED_STAGE, TrackImportError, import_match
from app.pipeline.ingestion import build_frames_track
from app.storage import EVENTS_NAME, MANIFEST_NAME, manifest_path, track_path
from tests.test_bounce_rules import FPS, N, _ball, _court, _players
from tests.test_worker import write_results

COLAB_ID = 99
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "import_tracks.py"


@pytest.fixture
def colab_folder(tmp_settings, tmp_path) -> Path:
    """A complete data/tracks/99 folder as Colab leaves it, outside DATA_DIR."""
    elsewhere = type(tmp_settings)(**{**tmp_settings.__dict__, "data_dir": tmp_path / "colab"})
    write_results(elsewhere, COLAB_ID)  # manifest + events + game states for match 99
    d = elsewhere.data_dir
    write_track(_ball(flags=[55], probs={55: 0.9}), track_path(d, COLAB_ID, "ball"), "ball")
    write_track(_court(), track_path(d, COLAB_ID, "court"), "court")
    write_track(_players(), track_path(d, COLAB_ID, "players"), "players")
    write_track(build_frames_track(N, FPS, []), track_path(d, COLAB_ID, "frames"), "frames")
    manifest = load_manifest(manifest_path(d, COLAB_ID))
    for stage in (StageName.FRAMES, StageName.BALL, StageName.COURT, StageName.PLAYERS, StageName.EVENTS):
        manifest.stages[stage] = StageManifest(status=StageStatus.DONE, finished_at=utcnow())
    save_manifest(manifest, manifest_path(d, COLAB_ID))
    return manifest_path(d, COLAB_ID).parent


@pytest.fixture
def db(db_url):
    upgrade_to_head(db_url)
    with db_session.get_session_factory()() as s:
        yield s


def _match(db, **kw) -> Match:
    m = Match(title="Final", status=MatchStatus.QUEUED.value, video_path="raw/1/video.mp4",
              fps=30.0, duration_s=10.0, **kw)
    db.add(m)
    db.flush()
    db.add(Job(match_id=m.id))
    db.commit()
    return m


def test_import_loads_results_and_renumbers(tmp_settings, db, colab_folder):
    m = _match(db)
    summary = import_match(tmp_settings, db, m.id, colab_folder)
    assert (summary.match_id, summary.events, summary.states, summary.warnings) == (1, 1, 2, [])

    dest = manifest_path(tmp_settings.data_dir, 1).parent
    manifest = load_manifest(dest / MANIFEST_NAME)
    assert manifest.match_id == 1 and manifest.video.path == "raw/1/video.mp4"
    assert Event.model_validate_json((dest / EVENTS_NAME).read_text().splitlines()[0]).match_id == 1
    assert (colab_folder / EVENTS_NAME).read_text().count('"match_id":99') == 1  # source untouched

    db.expire_all()
    match = db.get(Match, 1)
    assert (match.status, match.progress, match.frame_count) == ("completed", 1.0, 301)
    job = db.scalars(select(Job)).one()
    assert (job.status, job.stage) == ("done", IMPORTED_STAGE)
    assert db.scalars(select(EventRow.match_id)).all() == [1]
    assert len(db.scalars(select(GameStateRow)).all()) == 2


def test_import_warns_when_video_length_differs(tmp_settings, db, colab_folder):
    m = _match(db)
    m.duration_s = 60.0
    db.commit()
    warnings = import_match(tmp_settings, db, m.id, colab_folder).warnings
    assert any("301 frames" in w for w in warnings)


def test_existing_tracks_are_set_aside(tmp_settings, db, colab_folder):
    m = _match(db)
    old = manifest_path(tmp_settings.data_dir, 1, create_dir=True).with_name("old.txt")
    old.write_text("old run")
    import_match(tmp_settings, db, m.id, colab_folder)
    assert not old.exists()
    assert [p.read_text() for p in (tmp_settings.data_dir / "orphans").glob("tracks_1_*/old.txt")] == ["old run"]


@pytest.mark.parametrize("broken", ["players.parquet", MANIFEST_NAME, EVENTS_NAME])
def test_missing_file_refused(tmp_settings, db, colab_folder, broken):
    m = _match(db)
    (colab_folder / broken).unlink()
    with pytest.raises(TrackImportError):
        import_match(tmp_settings, db, m.id, colab_folder)
    db.expire_all()
    assert db.get(Match, m.id).status == "queued"


def test_track_breaking_contract_refused(tmp_settings, db, colab_folder):
    m = _match(db)
    write_track(_court(), colab_folder / "players.parquet", "court")  # court columns where players belong
    with pytest.raises(TrackImportError, match="players.parquet"):
        import_match(tmp_settings, db, m.id, colab_folder)


def test_refused_while_running_or_unknown(tmp_settings, db, colab_folder):
    with pytest.raises(TrackImportError, match="upload its video"):
        import_match(tmp_settings, db, 5, colab_folder)
    m = _match(db)
    db.scalars(select(Job)).one().status = "running"
    db.commit()
    with pytest.raises(TrackImportError, match="being processed"):
        import_match(tmp_settings, db, m.id, colab_folder)


def test_same_run_into_two_matches_refused(tmp_settings, db, colab_folder):
    import_match(tmp_settings, db, _match(db).id, colab_folder)
    with pytest.raises(TrackImportError, match="already loaded"):
        import_match(tmp_settings, db, _match(db).id, colab_folder)


def test_script(tmp_settings, db, colab_folder, monkeypatch, capsys):
    _match(db)
    spec = importlib.util.spec_from_file_location("import_tracks_script", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "get_settings", lambda: tmp_settings)
    assert module.main(["--match-id", "1", "--from", str(colab_folder)]) == 0
    assert "1 events, 2 score states" in capsys.readouterr().out
    assert module.main(["--match-id", "8", "--from", str(colab_folder)]) == 1
