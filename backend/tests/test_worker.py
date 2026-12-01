"""Worker, job launcher and results loading (refinement 1; FR17.1, FR17.16)."""

import dataclasses
import os
import subprocess
import sys
import textwrap

import pytest
from sqlalchemy import select

from app.contracts.events import Event, EventType
from app.contracts.game_state import GameState, MatchPhase
from app.contracts.manifest import RunManifest, StageName, VideoInfo, save_manifest
from app.db import session as db_session
from app.db.migrate import upgrade_to_head
from app.db.models import EventRow, GameStateRow, Job, JobStatus, Match, MatchStatus, User
from app.jobs import STALE_WORKER_MESSAGE, pid_alive, start_worker_if_idle
from app.pipeline.orchestrator import StageFailed
from app.results import load_results, state_times
from app.runners import local as local_runner
from app.storage import EVENTS_NAME, GAME_STATES_NAME, manifest_path, result_path
from app.worker import failure_message, process_match


@pytest.fixture
def factory(db_url):
    upgrade_to_head(db_url)
    return db_session.get_session_factory()


@pytest.fixture
def owner(factory) -> int:
    with factory() as s:
        u = User(email="o@example.com", username="o", password_hash="h", full_name="O", status="active")
        s.add(u)
        s.commit()
        return u.id


def _queued_match(factory, owner: int, title: str = "m") -> int:
    with factory() as s:
        m = Match(title=title, owner_id=owner, status=MatchStatus.QUEUED.value, video_path="raw/1/video.mp4", best_of=5)
        s.add(m)
        s.flush()
        s.add(Job(match_id=m.id))
        s.commit()
        return m.id


def write_results(settings, match_id: int) -> tuple[Event, GameState, GameState]:
    """What the events stage leaves on disk: manifest, one ace and the two score states."""
    info = VideoInfo(path=f"raw/{match_id}/video.mp4", fps=30.0, frame_count=301, width=1280, height=720)
    m_path = manifest_path(settings.data_dir, match_id, create_dir=True)
    save_manifest(RunManifest(match_id=match_id, video=info), m_path)
    ace = Event(match_id=match_id, type=EventType.ACE, frame_idx=120, t_ms=4000, player_id=1, serve_number=1,
                ends_point=True, point_winner=1)
    base = dict(match_id=match_id, games=(0, 0), sets_won=(0, 0), server=1, serve_number=1, best_of=5)
    start = GameState(**base, points=(0, 0), point_display=("0", "0"), serve_side="deuce",
                      phase=MatchPhase.NOT_STARTED)
    after = GameState(**base, after_event_id=ace.event_id, points=(1, 0), point_display=("15", "0"),
                      serve_side="ad", phase=MatchPhase.IN_PROGRESS)
    result_path(settings.data_dir, match_id, EVENTS_NAME).write_text(ace.model_dump_json() + "\n")
    result_path(settings.data_dir, match_id, GAME_STATES_NAME).write_text(
        start.model_dump_json() + "\n" + after.model_dump_json() + "\n")
    return ace, start, after


# ---------------------------------------------------------------- worker


def test_worker_completes_match_and_loads_results(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)
    calls = {}

    def runner(settings, match_id, on_progress, *, video, best_of):
        calls.update(video=video, best_of=best_of)
        on_progress(StageName.BALL, 0.3)
        write_results(settings, match_id)

    assert process_match(tmp_settings, factory, mid, runner=runner) is True
    assert calls == {"video": tmp_settings.data_dir / "raw/1/video.mp4", "best_of": 5}
    with factory() as s:
        job, match = s.scalars(select(Job)).one(), s.get(Match, mid)
        assert (job.status, job.progress, job.stage, job.pid) == (JobStatus.DONE.value, 1.0, "ball", os.getpid())
        assert job.started_at and job.finished_at and job.error is None
        assert (match.status, match.progress, match.frame_count, match.duration_s) == ("completed", 1.0, 301, 10.033)
        assert [e.type for e in s.scalars(select(EventRow))] == ["ace"]
        assert [r.t_ms for r in s.scalars(select(GameStateRow).order_by(GameStateRow.id))] == [0, 4000]


def test_worker_writes_progress_while_running(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)
    seen = []

    def runner(settings, match_id, on_progress, **_kw):
        on_progress(StageName.COURT, 0.6)
        with factory() as s:
            job, match = s.scalars(select(Job)).one(), s.get(Match, match_id)
            seen.append((job.status, job.stage, job.progress, match.status, match.progress))
        write_results(settings, match_id)

    process_match(tmp_settings, factory, mid, runner=runner)
    assert seen == [("running", "court", 0.6, "processing", 0.6)]


def test_worker_records_failure_with_stage(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)

    def runner(settings, match_id, on_progress, **_kw):
        on_progress(StageName.BALL, 0.1)
        raise StageFailed(StageName.COURT, RuntimeError("no court keypoints"))

    assert process_match(tmp_settings, factory, mid, runner=runner) is False
    with factory() as s:
        job, match = s.scalars(select(Job)).one(), s.get(Match, mid)
        assert job.status == "failed" and job.finished_at is not None
        assert job.error == "Processing stopped at the court stage: no court keypoints"
        assert (match.status, match.error_message) == ("failed", job.error)


def test_failure_message_without_stage():
    assert failure_message(ValueError("bad"), None) == "Processing stopped: bad"


def test_worker_fails_when_results_missing(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)
    assert process_match(tmp_settings, factory, mid, runner=lambda *a, **k: None) is False
    with factory() as s:
        assert "events stage has not run" in s.get(Match, mid).error_message


def test_worker_by_hand_creates_a_job(tmp_settings, factory, owner):
    with factory() as s:
        m = Match(title="manual", owner_id=owner, status=MatchStatus.FAILED.value)
        s.add(m)
        s.commit()
        mid = m.id
    process_match(tmp_settings, factory, mid, runner=lambda st, m_id, *a, **k: write_results(st, m_id))
    with factory() as s:
        assert s.scalars(select(Job)).one().status == "done"


def test_unknown_match_raises(tmp_settings, factory):
    with pytest.raises(LookupError):
        process_match(tmp_settings, factory, 99, runner=lambda *a, **k: None)


# ---------------------------------------------------------------- results


def test_load_results_replaces_previous_rows(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)
    write_results(tmp_settings, mid)
    with factory() as s:
        load_results(s, tmp_settings.data_dir, mid)
        s.commit()
        load_results(s, tmp_settings.data_dir, mid)
        s.commit()
        assert len(s.scalars(select(EventRow)).all()) == 1 and len(s.scalars(select(GameStateRow)).all()) == 2


def test_load_results_refuses_other_match_ids(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)
    write_results(tmp_settings, mid)
    (tmp_settings.data_dir / "tracks" / "2").mkdir(parents=True)
    for name in (EVENTS_NAME, GAME_STATES_NAME):
        copied = result_path(tmp_settings.data_dir, mid, name).read_text()
        result_path(tmp_settings.data_dir, 2, name).write_text(copied)
    with factory() as s, pytest.raises(ValueError, match="belong to match 1"):
        load_results(s, tmp_settings.data_dir, 2)


def test_state_times_need_known_events(tmp_settings):
    ace, start, after = write_results(tmp_settings, 1)
    assert state_times([ace], [start, after]) == [0, 4000]
    with pytest.raises(ValueError, match="unknown event"):
        state_times([], [after])


# ---------------------------------------------------------------- launcher


@pytest.fixture
def vision_settings(tmp_settings, tmp_path):
    fake_python = tmp_path / "python.exe"
    fake_python.write_bytes(b"")
    return dataclasses.replace(tmp_settings, vision_python=fake_python)


class FakeLauncher:
    def __init__(self, pid: int = os.getpid()):
        self.pid, self.started = pid, []

    def __call__(self, settings, match_id):
        self.started.append(match_id)
        return self.pid


def test_starts_oldest_queued_job(vision_settings, factory, owner):
    first, second = _queued_match(factory, owner, "a"), _queued_match(factory, owner, "b")
    launcher = FakeLauncher()
    with factory() as s:
        job = start_worker_if_idle(vision_settings, s, launcher)
        assert job.match_id == first and launcher.started == [first]
        assert (job.status, job.pid) == ("running", os.getpid())
        assert s.get(Match, first).status == "processing" and s.get(Match, second).status == "queued"


def test_one_job_at_a_time(vision_settings, factory, owner):
    _queued_match(factory, owner, "a")
    _queued_match(factory, owner, "b")
    launcher = FakeLauncher()
    with factory() as s:
        start_worker_if_idle(vision_settings, s, launcher)
        assert start_worker_if_idle(vision_settings, s, launcher) is None
    assert len(launcher.started) == 1


def test_dead_worker_is_failed_and_queue_moves_on(vision_settings, factory, owner):
    first, second = _queued_match(factory, owner, "a"), _queued_match(factory, owner, "b")
    with factory() as s:
        s.scalars(select(Job).where(Job.match_id == first)).one().status = "running"  # pid None: no worker
        s.commit()
        job = start_worker_if_idle(vision_settings, s, FakeLauncher())
        assert job.match_id == second
        assert (s.get(Match, first).status, s.get(Match, first).error_message) == ("failed", STALE_WORKER_MESSAGE)


def test_without_vision_python_jobs_stay_queued(tmp_settings, factory, owner):
    mid = _queued_match(factory, owner)
    launcher = FakeLauncher()
    with factory() as s:
        assert start_worker_if_idle(tmp_settings, s, launcher) is None
        assert s.get(Match, mid).status == "queued" and launcher.started == []


def test_launch_error_fails_the_job(vision_settings, factory, owner):
    mid = _queued_match(factory, owner)

    def broken(settings, match_id):
        raise OSError("access denied")

    with factory() as s:
        assert start_worker_if_idle(vision_settings, s, broken) is None
        assert "could not be started: access denied" in s.get(Match, mid).error_message


def test_pid_alive():
    assert pid_alive(os.getpid())
    assert not pid_alive(None) and not pid_alive(0)
    finished = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True)
    assert not pid_alive(int(finished.stdout))


def test_popen_worker_starts_detached_process(tmp_settings, tmp_path, monkeypatch):
    script = tmp_path / "fake_worker.py"
    marker = tmp_path / "ran.txt"
    script.write_text(textwrap.dedent(f"""
        import sys
        open({str(marker)!r}, "w").write(" ".join(sys.argv[1:]))
    """))
    # popen_worker moved from app/jobs.py to app/runners/local.py in Phase 4b (same code).
    monkeypatch.setattr(local_runner, "WORKER_SCRIPT", script)
    settings = dataclasses.replace(tmp_settings, vision_python=type(tmp_path)(sys.executable))
    pid = local_runner.popen_worker(settings, 7)
    assert pid > 0
    for _ in range(100):
        if marker.exists() and marker.read_text():
            break
        import time
        time.sleep(0.05)
    assert marker.read_text() == "--match-id 7"
    assert (settings.log_dir / "worker_7.log").exists()
