"""Module 3: court keypoints and homography (TennisCourtDetector).

For every frame the network predicts 14 keypoint heatmaps; TennisProject's
post-processing refines them and picks the best homography to its reference
court. That homography is converted to the contract's pixel -> metres form
(geometry.py). The stored keypoints are the 14 court points projected back with
that homography, so they are complete and consistent even when the network
missed some; `reproj_error_px` says how well the detected points agree.
"""

from __future__ import annotations

import logging
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

from app.contracts.court import KEYPOINTS_M, NET_POST_X_M, NUM_KEYPOINTS
from app.contracts.manifest import ModelInfo
from app.pipeline.geometry import apply_homography, metres_to_pixel_matrix, pixel_to_metres_matrix
from app.pipeline.third_party import TENNIS_PROJECT_COMMIT, use_tennis_project
from app.pipeline.video import FrameReader, frame_times_ms, read_frames

logger = logging.getLogger(__name__)

COURT_MODEL = ModelInfo(
    name="TennisCourtDetector (TennisProject)", weights="court_model.pt", version=TENNIS_PROJECT_COMMIT
)

MODEL_WIDTH, MODEL_HEIGHT = 640, 360
# A homography is only "valid" when the detected keypoints sit this close to the fitted court
# (pixels, for 720p video; scaled with the frame height).
MAX_REPROJ_ERROR_PX_720P = 15.0
# Detect the court on every COURT_STRIDE-th frame and reuse the nearest detection in between
# (speed fix 2). 10 was chosen by measuring the change in bounce positions on a full match video.
COURT_STRIDE = 10
# FR17.10: a frame without a usable court takes the last valid one of the same camera shot, if that
# is at most this long ago (e.g. a player or the umpire briefly covers the lines).
COURT_HOLD_S = 2.0
UNREFINED_KEYPOINTS = (8, 9, 12)  # TennisProject skips line refinement for these

_KEYPOINTS_M_XY = np.array([(x, y) for _, x, y in KEYPOINTS_M], dtype=np.float64)
_NET_POSTS_M = np.array([(-NET_POST_X_M, 0.0), (NET_POST_X_M, 0.0)])


class CourtDetector:
    def __init__(self, weights: Path, device: str):
        if not weights.exists():
            raise FileNotFoundError(f"Court model weights not found: {weights}")
        use_tennis_project()
        import torch
        from court_detection_net import CourtDetectorNet
        from homography import get_trans_matrix
        from postprocess import refine_kps

        self._torch = torch
        self._get_trans_matrix = get_trans_matrix
        self._refine_kps = refine_kps
        self.device = device
        self.model = CourtDetectorNet(str(weights), device).model

    def detect(self, frame: np.ndarray) -> tuple[np.ndarray | None, list[tuple[float, float] | None]]:
        """Return (frame -> reference-court homography or None, detected keypoints in pixels)."""
        h, w = frame.shape[:2]
        sx, sy = w / MODEL_WIDTH, h / MODEL_HEIGHT
        img = cv2.resize(frame, (MODEL_WIDTH, MODEL_HEIGHT)).astype(np.float32) / 255.0
        inp = self._torch.from_numpy(np.rollaxis(img, 2, 0)).unsqueeze(0).to(self.device)
        with self._torch.inference_mode():
            pred = self._torch.sigmoid(self.model(inp)[0]).cpu().numpy()

        points: list[tuple[float, float] | None] = []
        for k in range(NUM_KEYPOINTS):
            heatmap = (pred[k] * 255).astype(np.uint8)
            _, heatmap = cv2.threshold(heatmap, 170, 255, cv2.THRESH_BINARY)
            circles = cv2.HoughCircles(heatmap, cv2.HOUGH_GRADIENT, dp=1, minDist=20, param1=50, param2=2,
                                       minRadius=10, maxRadius=25)
            if circles is None:
                points.append(None)
                continue
            x, y = circles[0][0][0] * sx, circles[0][0][1] * sy
            if k not in UNREFINED_KEYPOINTS:
                x, y = self._refine_kps(frame, int(y), int(x), crop_size=40)
            points.append((float(x), float(y)))

        ref_to_frame = self._get_trans_matrix(points)
        if ref_to_frame is None:
            return None, points
        return cv2.invert(ref_to_frame)[1], points

    def detect_chunk(
        self, video_path: Path, fps: float, start: int, end: int, reader: FrameReader | None = None,
        segment_ids: np.ndarray | None = None, stride: int = 1,
    ) -> pd.DataFrame:
        """Court rows for frames [start, end). `reader` keeps the video open between chunks.

        Speed fix 2 (2026-12-01): with `stride` > 1 and the camera segments, the court is detected
        only on key frames (see court_keyframes) and every other frame reuses the nearest key
        frame of the same camera shot. Per-frame detection is mostly CPU work (circle and line
        searches, homography fits), and the broadcast camera barely moves within a shot.
        Measured on a full US Open video, every 10th frame moved bounce positions by 2.7 cm on
        average (95% under 9 cm), well inside the detector's own uncertainty.
        """
        if segment_ids is None:
            stride = 1
        key = court_keyframes(segment_ids, start, end, stride) if stride > 1 else None
        detected: dict[int, dict] = {}
        stop = start  # one past the last frame read; the video may end before `end`
        for idx, frame in read_frames(video_path, start, end, reader):
            stop = idx + 1
            if key is None or key[idx - start]:
                frame_to_ref, points = self.detect(frame)
                detected[idx] = court_row(idx, frame_to_ref, points, frame.shape[0])
        if key is None:
            rows = list(detected.values())
        else:
            src = nearest_keyframes(segment_ids, start, stop, key[: stop - start])
            rows = [{**detected[int(s)], "frame_idx": f} for f, s in zip(range(start, stop), src, strict=True)]
        df = pd.DataFrame(rows)
        df.insert(1, "t_ms", frame_times_ms(df["frame_idx"].to_numpy(), fps))
        return df


def court_keyframes(segment_ids: np.ndarray, start: int, end: int, stride: int) -> np.ndarray:
    """Which frames of [start, end) get a court detection (speed fix 2).

    Every `stride`-th frame of the video, the first frame of every camera shot and the first
    frame of the chunk. So every frame has a key frame of its own shot inside its own chunk,
    and the result never depends on frames outside the chunk.
    """
    frames = np.arange(start, end)
    key = frames % stride == 0
    key[0] = True
    seg = segment_ids[start:end]
    key[1:] |= seg[1:] != seg[:-1]
    return key


def nearest_keyframes(segment_ids: np.ndarray, start: int, end: int, key: np.ndarray) -> np.ndarray:
    """For each frame of [start, end): the nearest key frame in the same camera shot (earlier on a tie)."""
    seg = segment_ids[start:end]
    n = len(key)
    src = np.empty(n, dtype=np.int64)
    prev = -1
    before = np.empty(n, dtype=np.int64)
    for i in range(n):  # nearest key frame at or before i in the same shot
        if i > 0 and seg[i] != seg[i - 1]:
            prev = -1
        if key[i]:
            prev = i
        before[i] = prev
    nxt = -1
    for i in range(n - 1, -1, -1):  # ... and at or after i
        if i < n - 1 and seg[i] != seg[i + 1]:
            nxt = -1
        if key[i]:
            nxt = i
        b = before[i]
        if b < 0 or (nxt >= 0 and nxt - i < i - b):
            src[i] = nxt
        else:
            src[i] = b
    return src + start


def empty_court_values() -> dict:
    row: dict = {"valid": False, "held": False}
    for i in range(NUM_KEYPOINTS):
        row[f"kp{i:02d}_x"] = np.nan
        row[f"kp{i:02d}_y"] = np.nan
    for r in range(3):
        for c in range(3):
            row[f"h{r}{c}"] = np.nan
    row.update(reproj_error_px=np.nan, net_x1=np.nan, net_y1=np.nan, net_x2=np.nan, net_y2=np.nan)
    return row


def court_row(
    frame_idx: int,
    frame_to_ref: np.ndarray | None,
    detected: list[tuple[float, float] | None],
    frame_height: int,
) -> dict:
    """One court.parquet row (without t_ms) from a frame -> reference homography and the detected keypoints."""
    row = {"frame_idx": frame_idx, **empty_court_values()}
    if frame_to_ref is None:
        return row
    to_m = pixel_to_metres_matrix(frame_to_ref)
    if not np.all(np.isfinite(to_m)):
        return row
    to_px = metres_to_pixel_matrix(to_m)
    kps = apply_homography(to_px, _KEYPOINTS_M_XY)
    errors = [np.hypot(kps[i, 0] - p[0], kps[i, 1] - p[1]) for i, p in enumerate(detected) if p is not None]
    reproj = float(np.mean(errors)) if errors else np.nan
    net = apply_homography(to_px, _NET_POSTS_M)

    for i in range(NUM_KEYPOINTS):
        row[f"kp{i:02d}_x"], row[f"kp{i:02d}_y"] = kps[i]
    for r in range(3):
        for c in range(3):
            row[f"h{r}{c}"] = to_m[r, c]
    row["reproj_error_px"] = reproj
    row["net_x1"], row["net_y1"], row["net_x2"], row["net_y2"] = net.ravel()
    row["valid"] = bool(np.isfinite(reproj) and reproj <= MAX_REPROJ_ERROR_PX_720P * frame_height / 720.0)
    return row


def hold_court(df: pd.DataFrame, segment_ids: np.ndarray, fps: float, max_hold_s: float = COURT_HOLD_S) -> pd.DataFrame:
    """Fill rows without a usable court from the last valid row of the same shot (FR17.10, Phase 5).

    Runs once on the merged court track (the court stage's finalize step). A filled row copies the
    keypoints, homography and net line of the source row and gets valid = True, held = True. Only
    detected rows are sources, so a court is never held for longer than `max_hold_s` in total, and
    never across a camera cut (a new shot can show a different view).
    """
    out = df.copy()
    valid = out["valid"].to_numpy(dtype=bool) & ~out["held"].to_numpy(dtype=bool)
    frames = out["frame_idx"].to_numpy()
    seg = segment_ids[frames]
    max_frames = max_hold_s * fps
    value_cols = [c for c in out.columns if c not in ("frame_idx", "t_ms", "valid", "held")]
    src = np.full(len(out), -1)
    last = -1
    for i in range(len(out)):
        if i > 0 and seg[i] != seg[i - 1]:
            last = -1
        if valid[i]:
            last = i
        elif last >= 0 and frames[i] - frames[last] <= max_frames:
            src[i] = last
    rows = np.flatnonzero(src >= 0)
    if len(rows):
        out.loc[out.index[rows], value_cols] = out.iloc[src[rows]][value_cols].to_numpy()
        out.loc[out.index[rows], ["valid", "held"]] = True
    return out


def homography_from_row(row: pd.Series) -> np.ndarray | None:
    """The pixel -> metres homography of a court.parquet row, or None when the row is not valid."""
    if not bool(row["valid"]):
        return None
    return np.array([[row[f"h{r}{c}"] for c in range(3)] for r in range(3)], dtype=np.float64)
