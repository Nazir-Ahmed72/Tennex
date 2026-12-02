"""Phase 5 (refinement 3; FR17.10, TS-10): court held up to 2 s, play / non-play shots, events in play only.

All on synthetic tracks: no video and no models.
"""

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.contracts.manifest import RunManifest, StageName, StageStatus, VideoInfo, load_manifest, save_manifest
from app.contracts.tracks import (
    COURT_SCHEMA,
    TRACKS_SCHEMA_VERSION,
    empty_track,
    file_schema_version,
    read_track,
    write_track,
)
from app.pipeline import play
from app.pipeline.bounce_rules import Hit
from app.pipeline.court import COURT_HOLD_S, empty_court_values, hold_court
from app.pipeline.event_engine import Bounce, Tracks, play_only
from app.pipeline.ingestion import build_frames_track
from app.storage import manifest_path, track_path

FPS = 10.0
MATCH = 5


def _court(valid: list[bool], h_value: float = 1.0) -> pd.DataFrame:
    """One court row per frame; valid rows get a homography whose h00 is `h_value` + frame/1000."""
    rows = []
    for f, ok in enumerate(valid):
        row = {"frame_idx": f, "t_ms": int(f * 1000 / FPS), **empty_court_values()}
        if ok:
            for c in COURT_SCHEMA.names:
                if c.startswith(("kp", "h", "net_")) and c != "held":
                    row[c] = 1.0
            row["h00"] = h_value + f / 1000
            row.update(valid=True, reproj_error_px=2.0)
        rows.append(row)
    return pd.DataFrame(rows)[COURT_SCHEMA.names]


def _players(frames_with_both: list[int], frames_with_one: list[int] = ()) -> pd.DataFrame:
    rows = []
    for f in sorted(set(frames_with_both) | set(frames_with_one)):
        ids = (1, 2) if f in frames_with_both else (1,)
        for pid in ids:
            rows.append({"frame_idx": f, "t_ms": int(f * 1000 / FPS), "player_id": pid, "track_id": pid,
                         "x1": 0.0, "y1": 0.0, "x2": 1.0, "y2": 1.0, "cx": 0.5, "cy": 0.5,
                         "court_x": 0.0, "court_y": 5.0 if pid == 1 else -5.0,
                         "court_half": "near" if pid == 1 else "far", "confidence": 0.9})
    return pd.DataFrame(rows) if rows else empty_track("players")


# ---------------------------------------------------------------- track format v2


def test_new_files_are_version_2_with_the_new_columns(tmp_path):
    frames = build_frames_track(5, FPS, [3])
    assert frames["is_play"].all()  # not classified yet: everything is play
    path = write_track(frames, tmp_path / "frames.parquet", "frames")
    assert TRACKS_SCHEMA_VERSION == 2 and file_schema_version(pq.read_table(path)) == 2
    assert "held" in empty_track("court").columns


def test_version_1_files_still_load_with_the_old_behaviour(tmp_path):
    """Matches processed before Phase 5: every frame counts as play, no court row is held."""
    old_frames = build_frames_track(4, FPS, [2]).drop(columns=["is_play"])
    old_court = _court([True, False, True, True]).drop(columns=["held"])
    for name, df in (("frames", old_frames), ("court", old_court)):
        table = pa.Table.from_pandas(df, preserve_index=False)
        pq.write_table(table.replace_schema_metadata({"tennex_track": name, "schema_version": "1"}),
                       tmp_path / f"{name}.parquet")
    frames = read_track(tmp_path / "frames.parquet", "frames")
    court = read_track(tmp_path / "court.parquet", "court")
    assert frames["is_play"].tolist() == [True] * 4
    assert court["held"].tolist() == [False] * 4


def test_a_current_file_missing_a_column_is_still_refused(tmp_path):
    df = build_frames_track(3, FPS, []).drop(columns=["is_play"])
    with pytest.raises(Exception, match="is_play"):
        write_track(df, tmp_path / "frames.parquet", "frames")


# ---------------------------------------------------------------- holding the court (FR17.10)


def test_gap_is_filled_from_the_last_valid_frame_and_marked_held():
    seg = np.zeros(8, int)
    court = _court([True, True, False, False, True, False, False, False])
    out = hold_court(court, seg, FPS, max_hold_s=0.2)  # 2 frames at 10 fps
    assert out["valid"].tolist() == [True, True, True, True, True, True, True, False]
    assert out["held"].tolist() == [False, False, True, True, False, True, True, False]
    assert out.loc[2, "h00"] == out.loc[3, "h00"] == court.loc[1, "h00"]  # copied from frame 1
    assert out.loc[6, "h00"] == court.loc[4, "h00"]
    assert np.isnan(out.loc[7, "h00"])  # 3 frames after the last valid one: too long


def test_court_is_never_held_across_a_camera_cut():
    seg = np.array([0, 0, 1, 1])
    out = hold_court(_court([True, True, False, False]), seg, FPS)
    assert out["valid"].tolist() == [True, True, False, False]
    assert not out["held"].any()


def test_hold_uses_the_two_second_default():
    assert COURT_HOLD_S == 2.0
    n = int(FPS * 3) + 1
    out = hold_court(_court([True] + [False] * (n - 1)), np.zeros(n, int), FPS)
    assert int(out["held"].sum()) == int(FPS * COURT_HOLD_S)


def test_hold_court_output_follows_the_contract(tmp_path):
    out = hold_court(_court([True, False, False]), np.zeros(3, int), FPS)
    write_track(out, tmp_path / "court.parquet", "court")
    assert read_track(tmp_path / "court.parquet", "court")["held"].tolist() == [False, True, True]


# ---------------------------------------------------------------- play / non-play shots


def _shot_frames(lengths: list[int]) -> pd.DataFrame:
    cuts = list(np.cumsum(lengths)[:-1])
    return build_frames_track(sum(lengths), FPS, cuts)


def test_shot_with_court_and_both_players_is_play():
    frames = _shot_frames([40])
    stats = play.shot_stats(frames, _court([True] * 40), _players(list(range(40))), FPS)
    assert [(s.court_ratio, s.players_ratio, s.is_play) for s in stats] == [(1.0, 1.0, True)]


@pytest.mark.parametrize(
    ("court_ok", "both_players", "length", "expected"),
    [
        (32, 28, 40, True),  # exactly 80% court and 70% players
        (31, 40, 40, False),  # court in 77.5%: a replay or close-up
        (40, 27, 40, False),  # both players in 67.5%: one player off screen (close-up)
        (9, 9, 9, False),  # 0.9 s: shorter than PLAY_MIN_DURATION_S
        (10, 10, 10, True),  # 1.0 s exactly
        (26, 26, 26, True),  # 2.6 s of real play (the US Open match point the old 3 s rule dropped)
    ],
)
def test_thresholds(court_ok, both_players, length, expected):
    frames = _shot_frames([length])
    court = _court([i < court_ok for i in range(length)])
    players = _players(list(range(both_players)), list(range(both_players, length)))
    assert play.shot_stats(frames, court, players, FPS)[0].is_play is expected


def test_held_court_rows_do_not_count_as_court():
    """A replay can borrow the court for 2 s; that must not make it look like play."""
    frames = _shot_frames([40])
    court = hold_court(_court([True] * 20 + [False] * 20), np.zeros(40, int), FPS)
    assert court["valid"].all()
    stats = play.shot_stats(frames, court, _players(list(range(40))), FPS)[0]
    assert stats.court_ratio == 0.5 and not stats.is_play


def test_every_frame_of_a_shot_gets_the_shot_decision():
    frames = _shot_frames([40, 40, 40])  # play, replay without court, play
    court = _court([True] * 40 + [False] * 40 + [True] * 40)
    players = _players(list(range(120)))
    out = play.classify_play(frames, court, players, FPS)
    assert out["is_play"].tolist() == [True] * 40 + [False] * 40 + [True] * 40
    assert out.drop(columns="is_play").equals(frames.drop(columns="is_play"))


def _write_match(settings, frames, court, players) -> None:
    info = VideoInfo(path="raw/5/v.mp4", fps=FPS, frame_count=len(frames), width=64, height=48)
    save_manifest(RunManifest(match_id=MATCH, video=info), manifest_path(settings.data_dir, MATCH, create_dir=True))
    for name, df in (("frames", frames), ("court", court), ("players", players)):
        write_track(df, track_path(settings.data_dir, MATCH, name, create_dir=True), name)


def test_mark_play_rewrites_frames_and_records_the_stage(tmp_settings):
    frames = _shot_frames([40, 40])
    _write_match(tmp_settings, frames, _court([True] * 40 + [False] * 40), _players(list(range(80))))
    stats = play.mark_play(tmp_settings, MATCH)
    assert [s.is_play for s in stats] == [True, False]
    saved = read_track(track_path(tmp_settings.data_dir, MATCH, "frames"), "frames")
    assert saved["is_play"].tolist() == [True] * 40 + [False] * 40
    stage = load_manifest(manifest_path(tmp_settings.data_dir, MATCH)).stages[StageName.PLAY]
    assert stage.status == StageStatus.DONE and stage.output == "frames.parquet"


# ---------------------------------------------------------------- event engine ignores non-play (TS-10)


def _tracks(is_play) -> Tracks:
    n = 6
    ball = pd.DataFrame({"frame_idx": range(n), "t_ms": [int(f * 100) for f in range(n)]})
    return Tracks(ball=ball, court=_court([True] * n), players=_players(list(range(n))),
                  segment_ids=np.zeros(n, int), fps=FPS, frame_height=720, is_play=is_play)


def test_hits_and_bounces_outside_play_are_dropped():
    tracks = _tracks(np.array([True, True, True, False, False, True]))
    hits = [Hit(1, "near"), Hit(3, "far"), Hit(5, "near")]
    bounces = [Bounce(2, 0, 0, (0.0, 1.0), False), Bounce(4, 0, 0, (0.0, -1.0), False)]
    kept_hits, kept_bounces = play_only(hits, bounces, tracks)
    assert [h.frame_idx for h in kept_hits] == [1, 5]
    assert [b.frame_idx for b in kept_bounces] == [2]


def test_without_a_classification_everything_is_play():
    tracks = _tracks(None)
    hits = [Hit(f, "near") for f in range(6)]
    assert play_only(hits, [], tracks)[0] == hits
