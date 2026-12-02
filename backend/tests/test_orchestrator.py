"""run_match order, resume, freshness, progress and failures, on fake stages (refinement 2)."""

from datetime import timedelta

import pytest

from app.contracts.common import utcnow
from app.contracts.manifest import (
    MANIFEST_SCHEMA_VERSION,
    RunManifest,
    StageManifest,
    StageName,
    StageStatus,
    VideoInfo,
    load_manifest,
    save_manifest,
)
from app.pipeline import orchestrator, vision
from app.pipeline.orchestrator import STAGE_ORDER, STAGE_WEIGHTS, StageFailed, overall_progress, run_match
from app.pipeline.stages import load_match_manifest, record_step, stage_is_done, stage_is_fresh
from app.storage import manifest_path, track_path

MATCH = 1


class FakeStages:
    """Stand-ins for every stage that write what the real ones record, and log the calls."""

    def __init__(self, settings, fail_at: StageName | None = None):
        self.settings, self.fail_at, self.calls = settings, fail_at, []

    def _check(self, stage: StageName) -> None:
        self.calls.append(stage)
        if stage == self.fail_at:
            raise RuntimeError(f"{stage.value} broke")

    def frames(self, settings, match_id, video, force):
        self._check(StageName.FRAMES)
        info = VideoInfo(path="raw/1/video.mp4", fps=25, frame_count=100, width=64, height=48)
        manifest = RunManifest(match_id=match_id, video=info)
        manifest.stages[StageName.FRAMES] = StageManifest(status=StageStatus.DONE, total_chunks=1,
                                                          completed_chunks=[0], finished_at=utcnow())
        save_manifest(manifest, manifest_path(settings.data_dir, match_id, create_dir=True))
        track_path(settings.data_dir, match_id, "frames").write_bytes(b"x")

    def chunked(self, stage: StageName):
        def run(settings, match_id, device, chunk_size, force, on_progress):
            self._check(stage)
            for done in (0.5, 1.0):
                on_progress(stage, done)
            manifest = load_match_manifest(settings, match_id)
            manifest.stages[stage] = StageManifest(status=StageStatus.DONE, total_chunks=1, completed_chunks=[0],
                                                   started_at=utcnow(), finished_at=utcnow())
            save_manifest(manifest, manifest_path(settings.data_dir, match_id))
            track_path(settings.data_dir, match_id, stage.value).write_bytes(b"x")
        return run

    def step(self, stage: StageName, output: str):
        def run(settings, match_id, *args):
            self._check(stage)
            with record_step(settings, match_id, stage, output=output):
                (manifest_path(settings.data_dir, match_id).parent / output).write_text("{}")
        return run


@pytest.fixture
def fakes(tmp_settings, monkeypatch):
    f = FakeStages(tmp_settings)
    monkeypatch.setattr(orchestrator, "_run_frames", f.frames)
    monkeypatch.setattr(vision, "run_ball", f.chunked(StageName.BALL))
    monkeypatch.setattr(vision, "run_court", f.chunked(StageName.COURT))
    monkeypatch.setattr(vision, "run_players", f.chunked(StageName.PLAYERS))
    monkeypatch.setattr(orchestrator, "_run_play", f.step(StageName.PLAY, "frames.parquet"))
    monkeypatch.setattr(orchestrator, "_run_bounce_rules", f.step(StageName.BOUNCE_RULES, "bounce_report.json"))
    monkeypatch.setattr(orchestrator, "_run_events", f.step(StageName.EVENTS, "events.jsonl"))
    monkeypatch.setattr("app.pipeline.device.get_device", lambda _wanted: "cpu")
    return f


def test_runs_every_stage_in_order_and_records_them(tmp_settings, fakes):
    manifest = run_match(tmp_settings, MATCH)
    assert fakes.calls == list(STAGE_ORDER)
    assert all(manifest.stages[s].status == StageStatus.DONE for s in STAGE_ORDER)
    assert manifest.stages[StageName.EVENTS].output == "events.jsonl"
    assert manifest.schema_version == MANIFEST_SCHEMA_VERSION == 3


def test_second_run_skips_finished_stages(tmp_settings, fakes):
    run_match(tmp_settings, MATCH)
    fakes.calls.clear()
    run_match(tmp_settings, MATCH)
    assert fakes.calls == []


def test_force_reruns_everything(tmp_settings, fakes):
    run_match(tmp_settings, MATCH)
    fakes.calls.clear()
    run_match(tmp_settings, MATCH, force=True)
    assert fakes.calls == list(STAGE_ORDER)


def test_rerun_ball_makes_bounce_rules_and_events_stale(tmp_settings, fakes):
    run_match(tmp_settings, MATCH)
    m_path = manifest_path(tmp_settings.data_dir, MATCH)
    manifest = load_manifest(m_path)
    manifest.stages[StageName.BALL].finished_at = utcnow() + timedelta(seconds=5)  # ball re-ran afterwards
    save_manifest(manifest, m_path)
    fakes.calls.clear()
    run_match(tmp_settings, MATCH)
    assert fakes.calls == [StageName.BOUNCE_RULES, StageName.EVENTS]  # play reads court + players, not ball


def test_rerun_players_makes_play_and_events_stale(tmp_settings, fakes):
    run_match(tmp_settings, MATCH)
    m_path = manifest_path(tmp_settings.data_dir, MATCH)
    manifest = load_manifest(m_path)
    manifest.stages[StageName.PLAYERS].finished_at = utcnow() + timedelta(seconds=5)
    save_manifest(manifest, m_path)
    fakes.calls.clear()
    run_match(tmp_settings, MATCH)
    assert fakes.calls == [StageName.PLAY, StageName.BOUNCE_RULES, StageName.EVENTS]


def test_progress_is_monotonic_and_ends_at_one(tmp_settings, fakes):
    seen = []
    run_match(tmp_settings, MATCH, lambda stage, p: seen.append((stage, p)))
    values = [p for _, p in seen]
    assert values == sorted(values) and values[0] == 0.0 and values[-1] == pytest.approx(1.0)
    assert {s for s, _ in seen} == set(STAGE_ORDER)


def test_weights_sum_to_one():
    assert sum(STAGE_WEIGHTS.values()) == pytest.approx(1.0)
    assert overall_progress(StageName.BALL, 0.5) == pytest.approx(0.05 + 0.45 / 2)


def test_failure_names_the_stage_and_resume_continues(tmp_settings, fakes):
    fakes.fail_at = StageName.COURT
    with pytest.raises(StageFailed) as info:
        run_match(tmp_settings, MATCH)
    assert info.value.stage == StageName.COURT and "court broke" in str(info.value)
    fakes.fail_at, fakes.calls = None, []
    run_match(tmp_settings, MATCH)
    assert fakes.calls == [StageName.COURT, StageName.PLAYERS, StageName.PLAY, StageName.BOUNCE_RULES,
                           StageName.EVENTS]


def test_not_ingested_without_video_fails_at_frames(tmp_settings):
    with pytest.raises(StageFailed) as info:
        run_match(tmp_settings, MATCH)
    assert info.value.stage == StageName.FRAMES


# ---------------------------------------------------------------- record_step and freshness


def _manifest(settings) -> None:
    info = VideoInfo(path="raw/1/v.mp4", fps=25, frame_count=10, width=64, height=48)
    save_manifest(RunManifest(match_id=MATCH, video=info), manifest_path(settings.data_dir, MATCH, create_dir=True))


def test_record_step_marks_failure_with_error(tmp_settings):
    _manifest(tmp_settings)
    with pytest.raises(ValueError), record_step(tmp_settings, MATCH, StageName.EVENTS, "events.jsonl"):
        raise ValueError("no hits")
    st = load_match_manifest(tmp_settings, MATCH).stages[StageName.EVENTS]
    assert st.status == StageStatus.FAILED and st.error == "ValueError: no hits"
    assert not stage_is_done(tmp_settings, MATCH, StageName.EVENTS)


def test_step_needs_its_output_file_to_count_as_done(tmp_settings):
    _manifest(tmp_settings)
    with record_step(tmp_settings, MATCH, StageName.EVENTS, "events.jsonl"):
        pass  # recorded done, but wrote nothing
    assert not stage_is_done(tmp_settings, MATCH, StageName.EVENTS)


def test_fresh_needs_every_upstream_stage_finished_before(tmp_settings):
    _manifest(tmp_settings)
    with record_step(tmp_settings, MATCH, StageName.BOUNCE_RULES, "bounce_report.json"):
        (manifest_path(tmp_settings.data_dir, MATCH).parent / "bounce_report.json").write_text("{}")
    assert not stage_is_fresh(tmp_settings, MATCH, StageName.BOUNCE_RULES, [StageName.BALL])  # no ball stage
    assert stage_is_fresh(tmp_settings, MATCH, StageName.BOUNCE_RULES, [])


def test_v1_manifest_loads_and_is_saved_as_current_version(tmp_settings):
    _manifest(tmp_settings)
    path = manifest_path(tmp_settings.data_dir, MATCH)
    path.write_text(path.read_text().replace('"schema_version": 3', '"schema_version": 1'))
    old = load_manifest(path)
    assert old.schema_version == 1
    save_manifest(old, path)
    assert load_manifest(path).schema_version == MANIFEST_SCHEMA_VERSION
