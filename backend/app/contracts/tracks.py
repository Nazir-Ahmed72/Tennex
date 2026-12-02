"""Per-frame track files (Parquet).

Four files per match in data/tracks/<match_id>/:
  frames.parquet   - Module 1: one row per frame (timestamps, camera cuts, play / non-play)
  ball.parquet     - Module 2: one row per frame
  court.parquet    - Module 3: one row per frame
  players.parquet  - Module 4: one row per frame AND player (up to 2 rows per frame)

Columns, types and rules are defined only here. write_track()/read_track()
validate every file, so a module can never write or read a malformed track.
A missing value (ball not visible, no homography, ...) is stored as null and
appears as NaN in pandas.

Versions (stored in each file's metadata):
  1  first version.
  2  (Phase 5, 2026-12-02) frames.is_play and court.held. Version 1 files still load: read_track
     adds is_play = True (not classified: everything counts as play, the old behaviour) and
     held = False (version 1 never held a homography).
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from app.contracts import ContractError
from app.contracts.court import NUM_KEYPOINTS

TRACKS_SCHEMA_VERSION = 2


def _f(name: str, typ: pa.DataType, nullable: bool = False) -> pa.Field:
    return pa.field(name, typ, nullable=nullable)


_TIME = [_f("frame_idx", pa.int32()), _f("t_ms", pa.int64())]

FRAMES_SCHEMA = pa.schema(
    _TIME
    + [
        # Increases by one after every camera cut; trackers reset when it changes.
        _f("segment_id", pa.int32()),
        # True on the first frame after a cut.
        _f("is_cut", pa.bool_()),
        # True when the frame's camera shot shows play (FR17.10, TS-10; app/pipeline/play.py).
        # Replays, close-ups and crowd shots are False. True until the PLAY step has classified it.
        _f("is_play", pa.bool_()),
    ]
)

BALL_SCHEMA = pa.schema(
    _TIME
    + [
        _f("x", pa.float32(), True),  # pixels, null when no position is known
        _f("y", pa.float32(), True),
        _f("visible", pa.bool_()),  # detected by the model in this frame
        _f("interpolated", pa.bool_()),  # x/y filled in by interpolation, not detected
        _f("confidence", pa.float32(), True),  # detector score 0..1
        _f("vx", pa.float32(), True),  # pixels per second
        _f("vy", pa.float32(), True),
        _f("speed", pa.float32(), True),
        _f("is_bounce", pa.bool_()),
        _f("bounce_prob", pa.float32(), True),
    ]
)

_KEYPOINT_FIELDS = [
    _f(f"kp{i:02d}_{axis}", pa.float32(), True) for i in range(NUM_KEYPOINTS) for axis in ("x", "y")
]
# Homography H (row-major) maps pixel (x, y, 1) to court metres; see contracts/court.py.
_HOMOGRAPHY_FIELDS = [_f(f"h{r}{c}", pa.float64(), True) for r in range(3) for c in range(3)]

COURT_SCHEMA = pa.schema(
    _TIME
    + [
        _f("valid", pa.bool_()),  # True when keypoints and homography are usable
        # True when this frame had no usable court and the row is a copy of the last valid one of
        # the same camera shot, at most COURT_HOLD_S earlier (FR17.10; court.hold_court).
        _f("held", pa.bool_()),
    ]
    + _KEYPOINT_FIELDS
    + _HOMOGRAPHY_FIELDS
    + [
        _f("reproj_error_px", pa.float32(), True),
        # Net line in pixels, from the left post (x1, y1) to the right post (x2, y2).
        _f("net_x1", pa.float32(), True),
        _f("net_y1", pa.float32(), True),
        _f("net_x2", pa.float32(), True),
        _f("net_y2", pa.float32(), True),
    ]
)

PLAYERS_SCHEMA = pa.schema(
    _TIME
    + [
        _f("player_id", pa.int8()),  # 1 or 2, stable for the whole match
        _f("track_id", pa.int32(), True),  # raw id from the YOLO tracker
        _f("x1", pa.float32()),  # bounding box, pixels
        _f("y1", pa.float32()),
        _f("x2", pa.float32()),
        _f("y2", pa.float32()),
        _f("cx", pa.float32()),  # bounding box centre, pixels
        _f("cy", pa.float32()),
        # Court position of the bottom-centre of the box (the feet), metres.
        _f("court_x", pa.float32(), True),
        _f("court_y", pa.float32(), True),
        _f("court_half", pa.string(), True),  # "near" | "far"
        _f("confidence", pa.float32(), True),
    ]
)

TRACK_SCHEMAS: dict[str, pa.Schema] = {
    "frames": FRAMES_SCHEMA,
    "ball": BALL_SCHEMA,
    "court": COURT_SCHEMA,
    "players": PLAYERS_SCHEMA,
}

# Which columns must be unique together (one row per frame, or per frame and player).
_ROW_KEYS = {
    "frames": ["frame_idx"],
    "ball": ["frame_idx"],
    "court": ["frame_idx"],
    "players": ["frame_idx", "player_id"],
}


def _schema(track: str) -> pa.Schema:
    try:
        return TRACK_SCHEMAS[track]
    except KeyError:
        raise ContractError(f"Unknown track {track!r}; expected one of {sorted(TRACK_SCHEMAS)}") from None


def empty_track(track: str) -> pd.DataFrame:
    """A zero-row DataFrame with the right columns and types."""
    return _schema(track).empty_table().to_pandas()


def _to_table(df: pd.DataFrame, track: str) -> pa.Table:
    """Check a DataFrame against the contract and convert it to an Arrow table.

    Collects every problem before raising, so one run shows everything that is wrong.
    """
    schema = _schema(track)
    expected = schema.names
    problems: list[str] = []

    missing = [c for c in expected if c not in df.columns]
    extra = [c for c in df.columns if c not in expected]
    if missing:
        problems.append(f"missing columns: {missing}")
    if extra:
        problems.append(f"unexpected columns: {extra}")
    if problems:
        raise ContractError(f"{track} track: " + "; ".join(problems))

    df = df[expected].reset_index(drop=True)

    for field in schema:
        if not field.nullable and df[field.name].isna().any():
            problems.append(f"column {field.name!r} must not contain nulls")

    if (df["frame_idx"] < 0).any():
        problems.append("frame_idx must be >= 0")
    if (df["t_ms"] < 0).any():
        problems.append("t_ms must be >= 0")
    if not df["frame_idx"].is_monotonic_increasing:
        problems.append("rows must be sorted by frame_idx")
    if df.duplicated(_ROW_KEYS[track]).any():
        problems.append(f"duplicate rows for key {_ROW_KEYS[track]}")

    if track == "players":
        if not df["player_id"].isin([1, 2]).all():
            problems.append("player_id must be 1 or 2")
        halves = df["court_half"].dropna()
        if not halves.isin(["near", "far"]).all():
            problems.append("court_half must be 'near', 'far' or null")

    if problems:
        raise ContractError(f"{track} track: " + "; ".join(problems))

    try:
        return pa.Table.from_pandas(df, schema=schema, preserve_index=False)
    except (pa.ArrowInvalid, pa.ArrowTypeError, TypeError, ValueError) as exc:
        raise ContractError(f"{track} track: a column has the wrong type ({exc})") from exc


def validate_track(df: pd.DataFrame, track: str) -> pd.DataFrame:
    """Return the DataFrame with columns in contract order and contract dtypes, or raise ContractError."""
    return _to_table(df, track).to_pandas()


def write_track(df: pd.DataFrame, path: Path, track: str) -> Path:
    """Validate and write a track file. Writes to a temp file first so a crash never leaves half a file."""
    table = _to_table(df, track)
    table = table.replace_schema_metadata({"tennex_track": track, "schema_version": str(TRACKS_SCHEMA_VERSION)})
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    pq.write_table(table, tmp)
    tmp.replace(path)
    return path


# Columns added in version 2, with the value they take in a version 1 file.
_ADDED_IN_V2 = {"frames": {"is_play": True}, "court": {"held": False}}


def file_schema_version(table: pa.Table) -> int:
    """The track version a file was written with (files without the metadata are version 1)."""
    meta = table.schema.metadata or {}
    return int(meta.get(b"schema_version", b"1"))


def _upgrade(df: pd.DataFrame, track: str, version: int) -> pd.DataFrame:
    """Bring an older file's rows to the current columns, with values that keep the old behaviour."""
    if version < 2:
        for column, value in _ADDED_IN_V2.get(track, {}).items():
            if column not in df.columns:
                df[column] = value
    return df


def read_track(path: Path, track: str) -> pd.DataFrame:
    """Read a track file (any version) and check it against the current contract."""
    if not path.exists():
        raise FileNotFoundError(f"Track file not found: {path}")
    table = pq.read_table(path)
    return validate_track(_upgrade(table.to_pandas(), track, file_schema_version(table)), track)


def describe_tracks() -> dict:
    """Plain-dict description of all track schemas (exported to contracts/json/tracks.json)."""
    return {
        "schema_version": TRACKS_SCHEMA_VERSION,
        "tracks": {
            name: {
                "row_key": _ROW_KEYS[name],
                "columns": [
                    {"name": f.name, "type": str(f.type), "nullable": f.nullable} for f in schema
                ],
            }
            for name, schema in TRACK_SCHEMAS.items()
        },
    }
