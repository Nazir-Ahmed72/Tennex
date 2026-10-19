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
from app.pipeline.video import frame_times_ms, iter_frames

logger = logging.getLogger(__name__)

COURT_MODEL = ModelInfo(
    name="TennisCourtDetector (TennisProject)", weights="court_model.pt", version=TENNIS_PROJECT_COMMIT
)

MODEL_WIDTH, MODEL_HEIGHT = 640, 360
# A homography is only "valid" when the detected keypoints sit this close to the fitted court
# (pixels, for 720p video; scaled with the frame height).
MAX_REPROJ_ERROR_PX_720P = 15.0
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

    def detect_chunk(self, video_path: Path, fps: float, start: int, end: int) -> pd.DataFrame:
        rows = []
        for idx, frame in iter_frames(video_path, start, end):
            frame_to_ref, points = self.detect(frame)
            rows.append(court_row(idx, frame_to_ref, points, frame.shape[0]))
        df = pd.DataFrame(rows)
        df.insert(1, "t_ms", frame_times_ms(df["frame_idx"].to_numpy(), fps))
        return df


def empty_court_values() -> dict:
    row: dict = {"valid": False}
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


def homography_from_row(row: pd.Series) -> np.ndarray | None:
    """The pixel -> metres homography of a court.parquet row, or None when the row is not valid."""
    if not bool(row["valid"]):
        return None
    return np.array([[row[f"h{r}{c}"] for c in range(3)] for r in range(3)], dtype=np.float64)
