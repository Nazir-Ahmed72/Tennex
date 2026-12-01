"""Module 4: player detection (YOLOv8) filtered to the two players on court.

YOLOv8 (COCO "person") with ByteTrack runs on every frame that has a valid
court homography. Each person's feet (bottom-centre of the box) are mapped to
court metres; people outside the court area plus a run-off margin are dropped
(spectators, line judges). On each half the player is the person that
continues the previous frame's player (same tracker id, else nearest), or,
at the start of a shot, the one closest to that half's baseline centre. This
leaves ball kids and the umpire out.

Player ids: 1 = near half, 2 = far half. Following a player after a change of
ends needs the score (Module 5), so ids are by half here; see `assign_player_ids`.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from app.contracts.court import DOUBLES_HALF_WIDTH_M, HALF_LENGTH_M, court_half
from app.contracts.manifest import ModelInfo
from app.pipeline.court import homography_from_row
from app.pipeline.geometry import apply_homography
from app.pipeline.video import FrameReader, frame_times_ms, read_frames

logger = logging.getLogger(__name__)

YOLO_WEIGHTS = "yolov8s.pt"
PERSON_CLASS = 0
MIN_CONFIDENCE = 0.25
SIDE_MARGIN_M = 2.0  # how far outside the doubles sidelines a player may stand
BACK_MARGIN_M = 6.5  # how far behind the baseline a player may stand
MAX_STEP_M = 1.5  # max movement per frame for "same player as last frame"
MAX_MISSING_FRAMES = 15  # after this many frames without the player, pick again from scratch

PLAYER_ID_BY_HALF = {"near": 1, "far": 2}


def player_model_info() -> ModelInfo:
    try:
        from ultralytics import __version__ as version
    except ImportError:
        version = None
    return ModelInfo(name="YOLOv8 + ByteTrack (Ultralytics, COCO person)", weights=YOLO_WEIGHTS, version=version)


@dataclass
class Candidate:
    box: tuple[float, float, float, float]
    confidence: float
    track_id: int | None
    court_x: float
    court_y: float

    @property
    def half(self) -> str:
        return court_half(self.court_y)


@dataclass
class Previous:
    frame_idx: int
    candidate: Candidate


def in_play_area(court_x: float, court_y: float) -> bool:
    return abs(court_x) <= DOUBLES_HALF_WIDTH_M + SIDE_MARGIN_M and abs(court_y) <= HALF_LENGTH_M + BACK_MARGIN_M


def to_candidates(
    boxes: np.ndarray, confs: np.ndarray, track_ids: list[int | None], to_metres: np.ndarray
) -> list[Candidate]:
    if len(boxes) == 0:
        return []
    feet = np.column_stack(((boxes[:, 0] + boxes[:, 2]) / 2, boxes[:, 3]))
    court = apply_homography(to_metres, feet)
    out = []
    for box, conf, tid, (cx, cy) in zip(boxes, confs, track_ids, court, strict=True):
        if np.isfinite(cx) and np.isfinite(cy) and in_play_area(cx, cy):
            out.append(Candidate(tuple(float(v) for v in box), float(conf), tid, float(cx), float(cy)))
    return out


def select_players(
    candidates: list[Candidate], frame_idx: int, previous: dict[str, Previous]
) -> dict[str, Candidate]:
    """Pick at most one candidate per half. `previous` holds the last pick per half (same shot only)."""
    chosen: dict[str, Candidate] = {}
    for half in ("near", "far"):
        pool = [c for c in candidates if c.half == half]
        if not pool:
            continue
        prev = previous.get(half)
        if prev is not None and frame_idx - prev.frame_idx > MAX_MISSING_FRAMES:
            prev = None
        pick = None
        if prev is not None:
            p = prev.candidate
            if p.track_id is not None:
                pick = next((c for c in pool if c.track_id == p.track_id), None)
            if pick is None:
                gap = frame_idx - prev.frame_idx
                dist = [np.hypot(c.court_x - p.court_x, c.court_y - p.court_y) for c in pool]
                i = int(np.argmin(dist))
                if dist[i] <= MAX_STEP_M * gap:
                    pick = pool[i]
        if pick is None:
            target_y = -HALF_LENGTH_M if half == "near" else HALF_LENGTH_M
            pick = min(pool, key=lambda c: np.hypot(c.court_x, c.court_y - target_y))
        chosen[half] = pick
    return chosen


def assign_player_ids(half: str) -> int:
    """Player id for a player on `half`. TODO(Module 5): swap after each change of ends."""
    return PLAYER_ID_BY_HALF[half]


def player_row(frame_idx: int, cand: Candidate) -> dict:
    x1, y1, x2, y2 = cand.box
    return {
        "frame_idx": frame_idx,
        "player_id": assign_player_ids(cand.half),
        "track_id": cand.track_id,
        "x1": x1, "y1": y1, "x2": x2, "y2": y2,
        "cx": (x1 + x2) / 2, "cy": (y1 + y2) / 2,
        "court_x": cand.court_x,
        "court_y": cand.court_y,
        "court_half": cand.half,
        "confidence": cand.confidence,
    }  # fmt: skip


def previous_from_rows(rows: pd.DataFrame) -> dict[str, Previous]:
    """Rebuild the selection state from the last frames of the previous chunk."""
    prev: dict[str, Previous] = {}
    for r in rows.itertuples(index=False):
        if r.court_half not in ("near", "far") or pd.isna(r.court_x):
            continue
        tid = None if pd.isna(r.track_id) else int(r.track_id)
        cand = Candidate((r.x1, r.y1, r.x2, r.y2), float(r.confidence), tid, float(r.court_x), float(r.court_y))
        prev[r.court_half] = Previous(int(r.frame_idx), cand)  # rows are sorted, so the last one wins
    return prev


def rows_to_frame(rows: list[dict], fps: float) -> pd.DataFrame:
    from app.contracts.tracks import empty_track

    if not rows:
        return empty_track("players")
    df = pd.DataFrame(rows).sort_values(["frame_idx", "player_id"], ignore_index=True)
    df.insert(1, "t_ms", frame_times_ms(df["frame_idx"].to_numpy(), fps))
    df["track_id"] = df["track_id"].astype("Int32")
    return df


class PlayerDetector:
    def __init__(self, weights: Path, device: str):
        from ultralytics import YOLO

        # Ultralytics downloads the official COCO weights to this path if they are missing.
        weights.parent.mkdir(parents=True, exist_ok=True)
        self.model = YOLO(str(weights))
        self.device = device

    def _reset_tracker(self) -> None:
        predictor = getattr(self.model, "predictor", None)
        for tracker in getattr(predictor, "trackers", None) or []:
            tracker.reset()

    def detect(self, frame: np.ndarray) -> tuple[np.ndarray, np.ndarray, list[int | None]]:
        result = self.model.track(frame, persist=True, classes=[PERSON_CLASS], conf=MIN_CONFIDENCE,
                                  device=self.device, verbose=False, tracker="bytetrack.yaml")[0]
        boxes = result.boxes
        if boxes is None or len(boxes) == 0:
            return np.empty((0, 4)), np.empty(0), []
        ids = boxes.id.int().tolist() if boxes.id is not None else [None] * len(boxes)
        return boxes.xyxy.cpu().numpy(), boxes.conf.cpu().numpy(), ids

    def detect_chunk(
        self, video_path: Path, fps: float, segment_ids: np.ndarray, court: pd.DataFrame,
        start: int, end: int, previous: pd.DataFrame | None, reader: FrameReader | None = None,
    ) -> pd.DataFrame:
        """Player rows for frames [start, end). `reader` keeps the video open between chunks."""
        court_by_frame = court.set_index("frame_idx")
        state = previous_from_rows(previous) if previous is not None else {}
        state = {h: p for h, p in state.items() if segment_ids[p.frame_idx] == segment_ids[start]}
        rows: list[dict] = []
        for idx, frame in read_frames(video_path, start, end, reader):
            if idx > 0 and segment_ids[idx] != segment_ids[idx - 1]:
                state = {}
                self._reset_tracker()
            to_metres = homography_from_row(court_by_frame.loc[idx]) if idx in court_by_frame.index else None
            if to_metres is None:
                continue
            boxes, confs, ids = self.detect(frame)
            chosen = select_players(to_candidates(boxes, confs, ids, to_metres), idx, state)
            for half, cand in chosen.items():
                state[half] = Previous(idx, cand)
                rows.append(player_row(idx, cand))
        return rows_to_frame(rows, fps)
