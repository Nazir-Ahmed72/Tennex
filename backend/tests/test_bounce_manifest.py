"""The bounce rules record their run in the manifest (BOUNCE_RULES stage) instead of comparing
file modification times; undo and pre-v2 manifests keep working (refinement 2)."""

import json
from datetime import timedelta

import pytest

from app.contracts.common import utcnow
from app.contracts.manifest import (
    RunManifest,
    StageManifest,
    StageName,
    StageStatus,
    VideoInfo,
    load_manifest,
    save_manifest,
)
from app.contracts.tracks import read_track, write_track
from app.pipeline.bounce_rules import LEGACY_MTIME_KEY, refine_match, undo_match
from app.pipeline.ingestion import build_frames_track
from app.storage import manifest_path, track_path
from tests.test_bounce_rules import FPS, N, _ball, _court, _players

MODEL_BOUNCES = [42, 55]
REFINED_BOUNCES = [28, 55]


def _bounces(path) -> list[int]:
    return read_track(path, "ball").loc[lambda b: b["is_bounce"], "frame_idx"].tolist()


@pytest.fixture
def match(tmp_settings):
    """Match 1 with model output whose refined bounces are known (see test_bounce_rules)."""
    d = tmp_settings.data_dir
    video = VideoInfo(path="raw/1/v.mp4", fps=FPS, frame_count=N, width=1280, height=720)
    manifest = RunManifest(match_id=1, video=video)
    manifest.stages[StageName.BALL] = StageManifest(status=StageStatus.DONE, total_chunks=1, completed_chunks=[0],
                                                    started_at=utcnow(), finished_at=utcnow())
    save_manifest(manifest, manifest_path(d, 1, create_dir=True))
    write_track(_ball(flags=MODEL_BOUNCES, probs={28: 0.3, 42: 0.9, 55: 0.9}), track_path(d, 1, "ball"), "ball")
    write_track(_court(), track_path(d, 1, "court"), "court")
    write_track(_players(), track_path(d, 1, "players"), "players")
    write_track(build_frames_track(N, FPS, []), track_path(d, 1, "frames"), "frames")
    return tmp_settings


def _stage(settings, stage):
    return load_manifest(manifest_path(settings.data_dir, 1)).stages.get(stage)


def test_refine_records_the_stage(match):
    refine_match(match, 1)
    st = _stage(match, StageName.BOUNCE_RULES)
    assert st.status == StageStatus.DONE and st.output == "bounce_report.json"
    assert st.started_at >= _stage(match, StageName.BALL).finished_at
    report = json.loads(track_path(match.data_dir, 1, "ball").with_name("bounce_report.json").read_text())
    assert LEGACY_MTIME_KEY not in report


def test_rerun_keeps_backup_as_model_output(match):
    refine_match(match, 1)
    refine_match(match, 1)
    backup = track_path(match.data_dir, 1, "ball").with_name("ball_model.parquet")
    assert _bounces(backup) == MODEL_BOUNCES
    assert _bounces(track_path(match.data_dir, 1, "ball")) == REFINED_BOUNCES


def test_new_ball_stage_output_becomes_the_backup(match):
    refine_match(match, 1)
    d = match.data_dir
    # The ball stage runs again and writes new model output with a different bounce.
    write_track(_ball(flags=[55, 58], probs={55: 0.9, 58: 0.5}), track_path(d, 1, "ball"), "ball")
    manifest = load_manifest(manifest_path(d, 1))
    manifest.stages[StageName.BALL].finished_at = utcnow() + timedelta(seconds=1)
    save_manifest(manifest, manifest_path(d, 1))
    refine_match(match, 1)
    assert _bounces(track_path(d, 1, "ball").with_name("ball_model.parquet")) == [55, 58]


def test_undo_restores_model_output_and_removes_the_stage(match):
    refine_match(match, 1)
    assert undo_match(match, 1)
    assert _bounces(track_path(match.data_dir, 1, "ball")) == MODEL_BOUNCES
    assert _stage(match, StageName.BOUNCE_RULES) is None
    assert refine_match(match, 1).final == REFINED_BOUNCES  # and it can be applied again


def test_pre_v2_manifest_uses_the_old_mtime_record(match):
    """A match refined by the old code: report with ball_mtime_ns, no BOUNCE_RULES stage."""
    d = match.data_dir
    refine_match(match, 1)
    manifest = load_manifest(manifest_path(d, 1))
    del manifest.stages[StageName.BOUNCE_RULES]
    save_manifest(manifest, manifest_path(d, 1))
    ball_path = track_path(d, 1, "ball")
    report_path = ball_path.with_name("bounce_report.json")
    report = json.loads(report_path.read_text())
    report_path.write_text(json.dumps({**report, LEGACY_MTIME_KEY: ball_path.stat().st_mtime_ns}))

    refine_match(match, 1)  # ball.parquet is the old refinement, so the backup must be kept
    assert _bounces(ball_path.with_name("ball_model.parquet")) == MODEL_BOUNCES
    assert _stage(match, StageName.BOUNCE_RULES).status == StageStatus.DONE
