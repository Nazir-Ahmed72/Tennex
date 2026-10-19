"""Homography helpers and the link between TennisCourtDetector's reference court and court metres.

TennisCourtDetector computes a homography from the video frame to its own
reference court image (CourtReference, about 100 px per metre, y pointing down
towards the near baseline). The contracts use court metres (contracts/court.py).
REF_TO_METRES converts between the two, so the stored homography maps
pixel -> metres directly.
"""

from __future__ import annotations

import cv2
import numpy as np

from app.contracts.court import KEYPOINTS_M

# The 14 keypoints of TennisProject's CourtReference.key_points, in reference-image pixels,
# in the same order as KEYPOINTS_M. tests/test_pipeline_vision.py checks they still match the clone.
REF_KEYPOINTS_PX: tuple[tuple[float, float], ...] = (
    (286, 561), (1379, 561),  # far baseline, doubles corners
    (286, 2935), (1379, 2935),  # near baseline, doubles corners
    (423, 561), (423, 2935),  # left singles sideline
    (1242, 561), (1242, 2935),  # right singles sideline
    (423, 1110), (1242, 1110),  # far service line
    (423, 2386), (1242, 2386),  # near service line
    (832, 1110), (832, 2386),  # centre service line
)  # fmt: skip


def _fit_ref_to_metres() -> np.ndarray:
    src = np.array(REF_KEYPOINTS_PX, dtype=np.float64)
    dst = np.array([(x, y) for _, x, y in KEYPOINTS_M], dtype=np.float64)
    matrix, _ = cv2.findHomography(src, dst, method=0)  # least squares over all 14 points
    return matrix / matrix[2, 2]


REF_TO_METRES = _fit_ref_to_metres()


def apply_homography(matrix: np.ndarray, points: np.ndarray) -> np.ndarray:
    """Map an (N, 2) array of points through a 3x3 homography."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 1, 2)
    return cv2.perspectiveTransform(pts, np.asarray(matrix, dtype=np.float64)).reshape(-1, 2)


def normalize(matrix: np.ndarray) -> np.ndarray:
    return matrix / matrix[2, 2]


def pixel_to_metres_matrix(frame_to_ref: np.ndarray) -> np.ndarray:
    """Turn a frame -> reference-court homography into the contract's pixel -> metres homography."""
    return normalize(REF_TO_METRES @ np.asarray(frame_to_ref, dtype=np.float64))


def metres_to_pixel_matrix(pixel_to_metres: np.ndarray) -> np.ndarray:
    return normalize(np.linalg.inv(pixel_to_metres))
