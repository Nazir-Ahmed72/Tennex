"""Per-frame track contracts, tested with small synthetic tracks."""

from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from app.contracts import ContractError
from app.contracts.court import KEYPOINTS_M, NUM_KEYPOINTS, SINGLES_POLYGON_M, court_half
from app.contracts.tracks import (
    TRACK_SCHEMAS,
    empty_track,
    read_track,
    validate_track,
    write_track,
)

FPS = 30


def _time(n: int) -> dict:
    idx = np.arange(n)
    return {"frame_idx": idx, "t_ms": np.round(idx * 1000 / FPS).astype(int)}


def make_frames(n=5) -> pd.DataFrame:
    return pd.DataFrame(
        {**_time(n), "segment_id": [0, 0, 1, 1, 1][:n], "is_cut": [False, False, True, False, False][:n],
         "is_play": [True, True, False, False, False][:n]}
    )


def make_ball(n=5) -> pd.DataFrame:
    x = np.array([100.0, 110.0, np.nan, 130.0, 140.0])[:n]
    return pd.DataFrame(
        {
            **_time(n),
            "x": x,
            "y": x / 2,
            "visible": ~np.isnan(x),
            "interpolated": [False] * n,
            "confidence": np.where(np.isnan(x), np.nan, 0.9),
            "vx": np.nan,
            "vy": np.nan,
            "speed": np.nan,
            "is_bounce": [False, False, False, True, False][:n],
            "bounce_prob": np.nan,
        }
    )


def make_court(n=3) -> pd.DataFrame:
    data = {**_time(n), "valid": [True] * n, "held": [False] * n}
    for i in range(NUM_KEYPOINTS):
        data[f"kp{i:02d}_x"] = float(i)
        data[f"kp{i:02d}_y"] = float(i * 2)
    for r in range(3):
        for c in range(3):
            data[f"h{r}{c}"] = 1.0 if r == c else 0.0
    data.update({"reproj_error_px": 1.5, "net_x1": 10.0, "net_y1": 20.0, "net_x2": 30.0, "net_y2": 20.0})
    return pd.DataFrame(data)


def make_players() -> pd.DataFrame:
    # Two frames, two players each.
    return pd.DataFrame(
        {
            "frame_idx": [0, 0, 1, 1],
            "t_ms": [0, 0, 33, 33],
            "player_id": [1, 2, 1, 2],
            "track_id": [4, 9, 4, 9],
            "x1": 10.0, "y1": 20.0, "x2": 50.0, "y2": 120.0,
            "cx": 30.0, "cy": 70.0,
            "court_x": [0.5, -1.0, 0.6, np.nan],
            "court_y": [-11.0, 11.5, -10.9, np.nan],
            "court_half": ["near", "far", "near", None],
            "confidence": 0.8,
        }
    )


MAKERS = {"frames": make_frames, "ball": make_ball, "court": make_court, "players": make_players}


def test_every_track_has_a_maker():
    assert set(MAKERS) == set(TRACK_SCHEMAS)


@pytest.mark.parametrize("track", sorted(TRACK_SCHEMAS))
def test_valid_track_round_trip(tmp_path: Path, track: str):
    df = MAKERS[track]()
    path = write_track(df, tmp_path / f"{track}.parquet", track)
    back = read_track(path, track)
    assert list(back.columns) == TRACK_SCHEMAS[track].names
    assert len(back) == len(df)
    # Types on disk are exactly the contract types, and metadata names the track.
    file_schema = pq.read_schema(path)
    assert file_schema.remove_metadata().equals(TRACK_SCHEMAS[track])
    assert file_schema.metadata[b"tennex_track"] == track.encode()
    assert not (tmp_path / f"{track}.parquet.tmp").exists()


def test_nulls_survive_round_trip(tmp_path: Path):
    back = read_track(write_track(make_ball(), tmp_path / "b.parquet", "ball"), "ball")
    assert np.isnan(back.loc[2, "x"]) and back.loc[3, "is_bounce"]
    assert back["frame_idx"].dtype == np.int32 and back["x"].dtype == np.float32


@pytest.mark.parametrize("track", sorted(TRACK_SCHEMAS))
def test_empty_track_is_valid(track: str):
    df = empty_track(track)
    assert len(df) == 0
    validate_track(df, track)


def test_column_order_is_normalised():
    df = make_frames()[["is_play", "is_cut", "segment_id", "t_ms", "frame_idx"]]
    assert list(validate_track(df, "frames").columns) == ["frame_idx", "t_ms", "segment_id", "is_cut", "is_play"]


@pytest.mark.parametrize(
    "mutate,message",
    [
        (lambda d: d.drop(columns=["visible"]), "missing columns"),
        (lambda d: d.assign(colour="yellow"), "unexpected columns"),
        (lambda d: d.assign(visible=[True, None, True, True, True]), "must not contain nulls"),
        (lambda d: d.iloc[::-1], "sorted by frame_idx"),
        (lambda d: d.assign(frame_idx=[0, 1, 1, 2, 3]), "duplicate rows"),
        (lambda d: d.assign(t_ms=[-1, 0, 1, 2, 3]), "t_ms must be >= 0"),
        (lambda d: d.assign(x=["a", "b", "c", "d", "e"]), "wrong type"),
    ],
)
def test_invalid_ball_track_rejected(mutate, message):
    with pytest.raises(ContractError, match=message):
        validate_track(mutate(make_ball()), "ball")


def test_invalid_players_rejected():
    with pytest.raises(ContractError, match="player_id must be 1 or 2"):
        validate_track(make_players().assign(player_id=[1, 3, 1, 2]), "players")
    with pytest.raises(ContractError, match="court_half"):
        validate_track(make_players().assign(court_half=["near", "left", "near", None]), "players")
    with pytest.raises(ContractError, match="duplicate rows"):
        validate_track(make_players().assign(player_id=[1, 1, 1, 2]), "players")


def test_errors_are_collected_together():
    df = make_ball().drop(columns=["visible"]).assign(colour="x")
    with pytest.raises(ContractError) as exc:
        validate_track(df, "ball")
    assert "missing columns" in str(exc.value) and "unexpected columns" in str(exc.value)


def test_unknown_track_and_missing_file(tmp_path: Path):
    with pytest.raises(ContractError, match="Unknown track"):
        validate_track(make_ball(), "racket")
    with pytest.raises(FileNotFoundError):
        read_track(tmp_path / "nope.parquet", "ball")


def test_court_geometry_constants():
    assert NUM_KEYPOINTS == 14
    names = [k[0] for k in KEYPOINTS_M]
    assert len(set(names)) == 14
    # Court is symmetric: every keypoint has a mirror image across the net (y -> -y).
    pts = {(x, y) for _, x, y in KEYPOINTS_M}
    assert all((x, -y) in pts for x, y in pts)
    assert SINGLES_POLYGON_M[0] == (-4.115, -11.885)
    assert court_half(-0.1) == "near" and court_half(3.0) == "far"
