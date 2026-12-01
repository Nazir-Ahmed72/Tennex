"""Phase 4b: processing on Google Colab through the Drive exchange folder.

A temporary folder plays the part of Google Drive, and a fake pipeline plays the part of the
models, so the whole round trip PC -> folder -> "Colab" -> folder -> PC -> database is tested.
"""

import dataclasses
from datetime import timedelta
from pathlib import Path

import pytest
from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, text

from app import colab_worker, exchange, sync_agent
from app.config import load_settings
from app.contracts.common import utcnow
from app.contracts.manifest import StageManifest, StageName, StageStatus, load_manifest, save_manifest
from app.contracts.tracks import write_track
from app.db import session as db_session
from app.db.migrate import alembic_config, upgrade_to_head
from app.db.models import EventRow, Job, Match, MatchStatus, User, UserRole
from app.jobs import queue_job, start_worker_if_idle
from app.pipeline.ingestion import build_frames_track
from app.pipeline.orchestrator import StageFailed
from app.runners import colab
from app.storage import manifest_path, raw_video_path, track_path
from tests.test_bounce_rules import FPS, N, _ball, _court, _players
from tests.test_worker import write_results

VIDEO_BYTES = b"not really a video, but the size is what the exchange checks" * 10


# ---------------------------------------------------------------- fixtures and helpers


@pytest.fixture
def colab_settings(tmp_settings, tmp_path):
    """Settings in colab mode, with a temporary folder standing in for the synced Drive folder."""
    drive = tmp_path / "drive" / "Tennex_gpu"
    (drive / "models").mkdir(parents=True)
    return dataclasses.replace(tmp_settings, processing_mode="colab", exchange_dir=drive)


@pytest.fixture
def factory(colab_settings):
    db_session.init_db(colab_settings.database_url)
    upgrade_to_head(colab_settings.database_url)
    yield db_session.get_session_factory()
    db_session.get_engine().dispose()
    db_session._engine = None
    db_session._session_factory = None


def _match(factory, settings, best_of: int = 3) -> int:
    """A queued, uploaded match: user, match row with a video on disk, queued job."""
    with factory() as s:
        user = s.scalar(select(User)) or User(email="o@example.com", username="o", password_hash="h",
                                              full_name="O", status="active")
        s.add(user)
        s.flush()
        m = Match(title="m", owner_id=user.id, best_of=best_of)
        s.add(m)
        s.flush()
        video = raw_video_path(settings.data_dir, m.id, create_dir=True)
        video.write_bytes(VIDEO_BYTES)
        m.video_path = video.relative_to(settings.data_dir).as_posix()
        queue_job(s, m)
        s.commit()
        return m.id


def fake_pipeline(settings, match_id, on_progress, *, video, best_of):
    """Stands in for run_match on Colab: reports progress and writes a complete, valid result
    folder into settings.data_dir (which is the job's data folder in the exchange)."""
    assert video.read_bytes() == VIDEO_BYTES and best_of in (3, 5)
    on_progress(StageName.BALL, 0.5)
    write_results(settings, match_id)
    d = settings.data_dir
    write_track(_ball(flags=[55], probs={55: 0.9}), track_path(d, match_id, "ball"), "ball")
    write_track(_court(), track_path(d, match_id, "court"), "court")
    write_track(_players(), track_path(d, match_id, "players"), "players")
    write_track(build_frames_track(N, FPS, []), track_path(d, match_id, "frames"), "frames")
    (track_path(d, match_id, "ball").parent / "chunks").mkdir(exist_ok=True)
    (track_path(d, match_id, "ball").parent / "chunks" / "00000.parquet").write_bytes(b"checkpoint")
    manifest = load_manifest(manifest_path(d, match_id))
    for stage in (StageName.FRAMES, StageName.BALL, StageName.COURT, StageName.PLAYERS, StageName.EVENTS):
        manifest.stages[stage] = StageManifest(status=StageStatus.DONE, finished_at=utcnow())
    save_manifest(manifest, manifest_path(d, match_id))
    on_progress(StageName.EVENTS, 1.0)


def failing_pipeline(settings, match_id, on_progress, **_kw):
    on_progress(StageName.COURT, 0.4)
    raise StageFailed(StageName.COURT, RuntimeError("no court keypoints"))


def _job(factory, match_id: int) -> Job:
    with factory() as s:
        return s.scalars(select(Job).where(Job.match_id == match_id).order_by(Job.id.desc())).first()


def _sent(factory, settings) -> int:
    """Queue one match and run the sync agent until it has been handed to Colab."""
    mid = _match(factory, settings)
    sync_agent.sync_once(settings, factory)  # starts the job (stage colab_sending)
    sync_agent.sync_once(settings, factory)  # copies the video and writes job.json
    return mid


# ---------------------------------------------------------------- settings and migration


def test_mode_defaults_to_local_and_colab_needs_a_folder(tmp_path):
    s = load_settings(env={}, root=tmp_path)
    assert (s.processing_mode, s.exchange_dir) == ("local", None)
    s = load_settings(env={"PROCESSING_MODE": "COLAB", "EXCHANGE_DIR": "G:/My Drive/Tennex_gpu"}, root=tmp_path)
    assert s.processing_mode == "colab" and s.exchange_dir == Path("G:/My Drive/Tennex_gpu")
    with pytest.raises(ValueError, match="EXCHANGE_DIR"):
        load_settings(env={"PROCESSING_MODE": "colab"}, root=tmp_path)
    with pytest.raises(ValueError, match="PROCESSING_MODE"):
        load_settings(env={"PROCESSING_MODE": "cloud"}, root=tmp_path)


def test_migration_marks_earlier_jobs_local(db_url):
    cfg = alembic_config(db_url)
    command.upgrade(cfg, "0002")
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(text("INSERT INTO matches (title, source_type, status, progress, visibility, best_of, "
                              "created_at, updated_at) VALUES ('m', 'upload', 'queued', 0, 'private', 3, "
                              "'2026-12-01', '2026-12-01')"))
            for status in ("done", "queued"):
                conn.execute(text(f"INSERT INTO jobs (match_id, status, progress, created_at) "
                                  f"VALUES (1, '{status}', 0, '2026-12-01')"))
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            assert conn.execute(text("SELECT status, runner FROM jobs ORDER BY id")).all() == [
                ("done", "local"), ("queued", None)]
    finally:
        engine.dispose()


# ---------------------------------------------------------------- the exchange files


def test_exchange_files_round_trip_and_half_files_read_as_missing(tmp_path):
    path = tmp_path / "job.json"
    assert exchange.read_json(path, exchange.JobTicket) is None
    ticket = exchange.JobTicket(match_id=3, job_id=8, video_size=10)
    exchange.write_json(path, ticket)
    assert exchange.read_json(path, exchange.JobTicket) == ticket
    path.write_text('{"match_id": 3, "job_')  # still syncing
    assert exchange.read_json(path, exchange.JobTicket) is None


def test_result_file_list_skips_chunks_and_detects_missing(tmp_path):
    (tmp_path / "chunks").mkdir()
    (tmp_path / "chunks" / "0.parquet").write_bytes(b"x")
    (tmp_path / "ball.parquet").write_bytes(b"12345")
    files = exchange.list_result_files(tmp_path)
    assert files == {"ball.parquet": 5}
    assert exchange.missing_result_files(tmp_path, files) == []
    assert exchange.missing_result_files(tmp_path, {"ball.parquet": 9, "court.parquet": 1}) == [
        "ball.parquet", "court.parquet"]


def test_job_folder_names(tmp_path):
    assert exchange.job_dir(tmp_path, 7).name == "match_7"
    (tmp_path / "jobs" / "match_7").mkdir(parents=True)
    (tmp_path / "jobs" / "notes").mkdir()
    assert [exchange.match_id_of(p) for p in exchange.job_folders(tmp_path)] == [7]
    assert exchange.job_video_path(tmp_path, 7) == tmp_path / "jobs/match_7/data/raw/7/video.mp4"


# ---------------------------------------------------------------- the queue in colab mode


def test_colab_mode_hands_the_job_to_colab(colab_settings, factory):
    mid = _match(factory, colab_settings)
    with factory() as s:
        job = start_worker_if_idle(colab_settings, s, launcher=lambda *_: pytest.fail("no local worker"))
        assert (job.status, job.runner, job.stage, job.pid) == ("running", "colab", colab.STAGE_SENDING, None)
        assert s.get(Match, mid).status == "processing"


def test_colab_mode_without_drive_folder_keeps_jobs_queued(colab_settings, factory):
    mid = _match(factory, colab_settings)
    missing = dataclasses.replace(colab_settings, exchange_dir=colab_settings.exchange_dir / "nope")
    with factory() as s:
        assert start_worker_if_idle(missing, s) is None  # never falls back to local silently
        assert s.get(Match, mid).status == "queued"


def test_job_pinned_to_local_runs_locally_in_colab_mode(colab_settings, factory, tmp_path):
    mid = _match(factory, colab_settings)
    fake_python = tmp_path / "python.exe"
    fake_python.write_bytes(b"")
    settings = dataclasses.replace(colab_settings, vision_python=fake_python)
    started = []
    with factory() as s:
        s.scalars(select(Job)).one().runner = "local"
        s.commit()
        job = start_worker_if_idle(settings, s, launcher=lambda _s, m: started.append(m) or 4242)
        assert (job.runner, job.pid, started) == ("local", 4242, [mid])


def test_colab_jobs_are_never_failed_as_dead_workers(colab_settings, factory):
    _sent(factory, colab_settings)
    with factory() as s:
        start_worker_if_idle(colab_settings, s)  # runs the dead-worker check
    assert _job(factory, 1).status == "running"


# ---------------------------------------------------------------- the full round trip


def test_round_trip_pc_to_colab_and_back(colab_settings, factory):
    drive = colab_settings.exchange_dir
    mid = _sent(factory, colab_settings)
    folder = exchange.job_dir(drive, mid)
    ticket = exchange.read_json(folder / exchange.TICKET_NAME, exchange.JobTicket)
    assert (ticket.match_id, ticket.video_size) == (mid, len(VIDEO_BYTES))
    assert exchange.job_video_path(drive, mid).read_bytes() == VIDEO_BYTES
    assert _job(factory, mid).stage == colab.STAGE_WAITING

    done = colab_worker.run_once(drive, "colab-test", runner=fake_pipeline)  # "Colab" works
    assert done.ok and "events.jsonl" in done.files and not any(f.startswith("chunks") for f in done.files)

    sync_agent.sync_once(colab_settings, factory)  # the PC imports
    job = _job(factory, mid)
    assert (job.status, job.runner, job.progress) == ("done", "colab", 1.0)
    with factory() as s:
        match = s.get(Match, mid)
        assert (match.status, match.frame_count) == ("completed", 301)
        assert [r.match_id for r in s.scalars(select(EventRow))] == [mid]
    local_tracks = manifest_path(colab_settings.data_dir, mid).parent
    assert (local_tracks / "events.jsonl").exists() and not (local_tracks / "chunks").exists()
    assert not folder.exists()  # Drive space freed after a successful import


def test_progress_from_colab_reaches_the_database(colab_settings, factory):
    mid = _sent(factory, colab_settings)
    folder = exchange.job_dir(colab_settings.exchange_dir, mid)
    job_id = _job(factory, mid).id
    exchange.write_json(folder / exchange.PROGRESS_NAME,
                        exchange.Progress(job_id=job_id, session="s", stage="ball", progress=0.31))
    sync_agent.sync_once(colab_settings, factory)
    job = _job(factory, mid)
    assert (job.stage, job.progress) == ("ball", 0.31)
    with factory() as s:
        assert s.get(Match, mid).progress == 0.31


def test_waits_for_results_to_sync_then_gives_up(colab_settings, factory, monkeypatch):
    mid = _sent(factory, colab_settings)
    colab_worker.run_once(colab_settings.exchange_dir, "s", runner=fake_pipeline)
    results = exchange.job_results_dir(colab_settings.exchange_dir, mid)
    (results / "events.jsonl").unlink()  # this file has not arrived from Drive yet
    sync_agent.sync_once(colab_settings, factory)
    assert (_job(factory, mid).status, _job(factory, mid).stage) == ("running", colab.STAGE_RECEIVING)

    monkeypatch.setattr(sync_agent, "RESULTS_SYNC_TIMEOUT", timedelta(seconds=-1))
    sync_agent.sync_once(colab_settings, factory)
    assert "never arrived" in _job(factory, mid).error


def test_colab_failure_is_shown_and_retry_resumes_in_the_same_folder(colab_settings, factory):
    drive = colab_settings.exchange_dir
    mid = _sent(factory, colab_settings)
    colab_worker.run_once(drive, "s", runner=failing_pipeline)
    sync_agent.sync_once(colab_settings, factory)
    with factory() as s:
        match = s.get(Match, mid)
        assert match.status == "failed"
        assert match.error_message == "Processing stopped at the court stage: no court keypoints"
    folder = exchange.job_dir(drive, mid)
    assert folder.exists()  # kept: a retry resumes from the chunks in it
    video_mtime = exchange.job_video_path(drive, mid).stat().st_mtime_ns

    with factory() as s:
        queue_job(s, s.get(Match, mid))
        s.commit()
    sync_agent.sync_once(colab_settings, factory)
    sync_agent.sync_once(colab_settings, factory)
    new_job = _job(factory, mid)
    assert exchange.read_json(folder / exchange.TICKET_NAME, exchange.JobTicket).job_id == new_job.id
    assert not (folder / exchange.DONE_NAME).exists()  # the old answer is gone
    assert exchange.job_video_path(drive, mid).stat().st_mtime_ns == video_mtime  # not copied again
    colab_worker.run_once(drive, "s", runner=fake_pipeline)
    sync_agent.sync_once(colab_settings, factory)
    assert _job(factory, mid).status == "done"


def test_results_breaking_the_contracts_fail_the_job(colab_settings, factory):
    mid = _sent(factory, colab_settings)

    def broken(settings, match_id, on_progress, **kw):
        fake_pipeline(settings, match_id, on_progress, **kw)
        track_path(settings.data_dir, match_id, "players").write_bytes(b"not parquet")

    colab_worker.run_once(colab_settings.exchange_dir, "s", runner=broken)
    sync_agent.sync_once(colab_settings, factory)
    assert "could not be imported" in _job(factory, mid).error


def test_queue_moves_on_to_the_next_match(colab_settings, factory):
    first = _sent(factory, colab_settings)
    second = _match(factory, colab_settings)
    colab_worker.run_once(colab_settings.exchange_dir, "s", runner=fake_pipeline)
    sync_agent.sync_once(colab_settings, factory)  # imports the first, starts the second
    assert _job(factory, first).status == "done"
    assert (_job(factory, second).status, _job(factory, second).runner) == ("running", "colab")


def test_tidy_removes_folders_of_deleted_matches_but_asks_a_busy_colab_to_stop(colab_settings, factory):
    drive = colab_settings.exchange_dir
    mid = _sent(factory, colab_settings)
    folder = exchange.job_dir(drive, mid)
    exchange.write_json(folder / exchange.CLAIM_NAME, exchange.Claim(job_id=_job(factory, mid).id, session="s"))
    with factory() as s:
        s.delete(s.get(Match, mid))
        s.commit()
    sync_agent.sync_once(colab_settings, factory)
    assert (folder / exchange.CANCEL_NAME).exists() and folder.exists()  # Colab may still be writing
    exchange.write_json(folder / exchange.DONE_NAME, exchange.Done(job_id=1, ok=False, cancelled=True))
    sync_agent.sync_once(colab_settings, factory)
    assert not folder.exists()


# ---------------------------------------------------------------- the Colab worker


def _ticket(drive: Path, match_id: int = 5, job_id: int = 9, size: int = len(VIDEO_BYTES)) -> exchange.JobTicket:
    ticket = exchange.JobTicket(match_id=match_id, job_id=job_id, video_size=size)
    video = exchange.job_video_path(drive, match_id)
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(VIDEO_BYTES)
    exchange.write_json(exchange.job_dir(drive, match_id) / exchange.TICKET_NAME, ticket)
    return ticket


def test_colab_waits_for_the_whole_video(tmp_path):
    _ticket(tmp_path, size=len(VIDEO_BYTES) + 1)  # Drive has not finished copying
    assert colab_worker.run_once(tmp_path, "s", runner=fake_pipeline) is None
    assert not (exchange.job_dir(tmp_path, 5) / exchange.CLAIM_NAME).exists()


def test_colab_writes_claim_progress_and_done(tmp_path):
    _ticket(tmp_path)
    done = colab_worker.run_once(tmp_path, "colab-a", runner=fake_pipeline)
    folder = exchange.job_dir(tmp_path, 5)
    assert exchange.read_json(folder / exchange.CLAIM_NAME, exchange.Claim).session == "colab-a"
    progress = exchange.read_json(folder / exchange.PROGRESS_NAME, exchange.Progress)
    assert (progress.stage, progress.progress) == ("events", 1.0)
    assert exchange.read_json(folder / exchange.DONE_NAME, exchange.Done) == done
    assert colab_worker.run_once(tmp_path, "colab-a", runner=fake_pipeline) is None  # done: not again


def test_colab_stops_when_the_pc_cancels(tmp_path):
    _ticket(tmp_path)

    def cancelled_midway(settings, match_id, on_progress, **_kw):
        exchange.request_cancel(tmp_path, match_id)
        on_progress(StageName.COURT, 0.4)

    done = colab_worker.run_once(tmp_path, "s", runner=cancelled_midway)
    assert (done.ok, done.cancelled) == (False, True)


def test_live_session_is_not_disturbed_but_a_dead_one_is_taken_over(tmp_path, monkeypatch):
    ticket = _ticket(tmp_path)
    folder = exchange.job_dir(tmp_path, 5)
    exchange.write_json(folder / exchange.CLAIM_NAME, exchange.Claim(job_id=ticket.job_id, session="colab-old"))
    exchange.write_json(folder / exchange.PROGRESS_NAME, exchange.Progress(
        job_id=ticket.job_id, session="colab-old", stage="ball", progress=0.2))
    assert colab_worker.pending_jobs(tmp_path, "colab-new") == []  # the old session is alive

    monkeypatch.setattr(colab_worker, "CLAIM_STALE_AFTER", timedelta(seconds=-1))
    assert [t.match_id for _f, t in colab_worker.pending_jobs(tmp_path, "colab-new")] == [5]


def test_heartbeat_rewrites_progress(tmp_path):
    ticket = _ticket(tmp_path)
    progress = colab_worker.ProgressFile(tmp_path, ticket, "s")
    path = exchange.job_dir(tmp_path, 5) / exchange.PROGRESS_NAME
    with colab_worker.Heartbeat(progress, interval_s=0.01):
        for _ in range(200):
            if path.exists():
                break
            import time
            time.sleep(0.01)
    assert exchange.read_json(path, exchange.Progress).session == "s"


# ---------------------------------------------------------------- API actions


@pytest.fixture
def colab_client(colab_settings, fast_bcrypt, monkeypatch):
    """The API in colab mode, without the background sync thread (tests call sync_once)."""
    from app import main

    monkeypatch.setattr(main, "SyncAgent", lambda *_a, **_k: None)
    with TestClient(main.create_app(colab_settings)) as client:
        yield client
    db_session.get_engine().dispose()
    db_session._engine = None
    db_session._session_factory = None


def _login(client, factory, role: UserRole = UserRole.GENERAL) -> dict[str, str]:
    from app.security import hash_password

    with factory() as s:
        user = s.scalar(select(User))
        user.password_hash, user.role = hash_password("secret123"), role.value
        s.commit()
        name = user.username
    token = client.post("/api/auth/login", json={"login": name, "password": "secret123"}).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_process_locally_moves_a_colab_job_to_this_pc(colab_client, colab_settings):
    factory = db_session.get_session_factory()
    mid = _sent(factory, colab_settings)
    resp = colab_client.post(f"/api/matches/{mid}/process_locally", headers=_login(colab_client, factory))
    assert resp.status_code == 200 and resp.json()["status"] == "queued"
    assert (exchange.job_dir(colab_settings.exchange_dir, mid) / exchange.CANCEL_NAME).exists()
    with factory() as s:
        jobs = s.scalars(select(Job).order_by(Job.id)).all()
        assert [(j.status, j.runner) for j in jobs] == [("failed", "colab"), ("queued", "local")]
        assert jobs[0].error == "Moved to this PC by the user"


def test_process_locally_refused_for_a_completed_match(colab_client, colab_settings):
    factory = db_session.get_session_factory()
    mid = _sent(factory, colab_settings)
    colab_worker.run_once(colab_settings.exchange_dir, "s", runner=fake_pipeline)
    sync_agent.sync_once(colab_settings, factory)
    resp = colab_client.post(f"/api/matches/{mid}/process_locally", headers=_login(colab_client, factory))
    assert resp.status_code == 409 and resp.json()["detail"]["code"] == "not_movable"


def test_a_match_on_colab_can_be_deleted(colab_client, colab_settings):
    factory = db_session.get_session_factory()
    mid = _sent(factory, colab_settings)
    resp = colab_client.delete(f"/api/matches/{mid}", headers=_login(colab_client, factory))
    assert resp.status_code == 204
    assert (exchange.job_dir(colab_settings.exchange_dir, mid) / exchange.CANCEL_NAME).exists()


def test_status_message_says_where_it_runs(colab_settings, factory):
    from app.api.routes import ws

    mid = _sent(factory, colab_settings)
    assert ws.snapshot(mid)["message"] == colab.STAGE_TEXT[colab.STAGE_WAITING]
    with factory() as s:
        s.get(Match, mid).status = MatchStatus.PROCESSING.value
        _job_row = s.scalars(select(Job)).one()
        _job_row.stage = "ball"
        s.commit()
    assert ws.snapshot(mid)["message"] == "Processing on Google Colab"
