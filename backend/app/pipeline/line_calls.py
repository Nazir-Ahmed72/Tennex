"""In/out decisions for bounces (Module 6 FE-8), with measurement uncertainty.

A ball is IN when any part of it touches the line. Court dimensions are measured
to the outside of the lines, so the ball is in while its centre is inside the
court polygon or less than one ball radius outside it.

The position of a bounce is measured, not known: the court keypoints and the ball
detection each have a few pixels of error, and a bounce estimated across a gap in
the ball track (rule R5) has more. That error, converted from pixels to metres at
the bounce location, is the uncertainty. A ball is called OUT only when it is
outside by more than ball radius + uncertainty; a ball that is closer is IN, but
flagged as a close call.
"""

from __future__ import annotations

from dataclasses import dataclass

import cv2
import numpy as np

from app.contracts.court import HALF_LENGTH_M, SERVICE_LINE_Y_M, SINGLES_HALF_WIDTH_M, SINGLES_POLYGON_M
from app.pipeline.geometry import apply_homography

BALL_RADIUS_M = 0.033
PIXEL_ERROR_DETECTED = 3.0  # court keypoints (~1.5 px) + ball centre (~2 px)
PIXEL_ERROR_ESTIMATED = 12.0  # bounce estimated from the ball's path across a gap
CLOSE_CALL_M = 0.30  # an IN this close to a line is reported as a close call


@dataclass(frozen=True)
class LineCall:
    call: str  # "in" | "out"
    margin_m: float  # signed distance of the ball centre to the line: > 0 inside, < 0 outside
    uncertainty_m: float
    close: bool  # the decision is within the uncertainty or very near a line


def rectangle(x0: float, x1: float, y0: float, y1: float) -> np.ndarray:
    return np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1)], dtype=np.float32)


SINGLES_COURT = np.array(SINGLES_POLYGON_M, dtype=np.float32)


def service_box(server_half: str, serve_side: str) -> np.ndarray:
    """The service box a serve must land in.

    The server stands on the `serve_side` ("deuce" = right of the centre mark from the server's view)
    and serves cross-court. The near player faces +y, so their right is +x; the far player's right is -x.
    """
    right_is_positive = server_half == "near"
    from_right = serve_side == "deuce"
    # Cross-court: a serve from the right lands in the receiver's box on the server's left.
    box_on_positive_x = right_is_positive != from_right
    x0, x1 = (0.0, SINGLES_HALF_WIDTH_M) if box_on_positive_x else (-SINGLES_HALF_WIDTH_M, 0.0)
    y0, y1 = (0.0, SERVICE_LINE_Y_M) if server_half == "near" else (-SERVICE_LINE_Y_M, 0.0)
    return rectangle(x0, x1, y0, y1)


def metres_per_pixel(pixel_to_metres: np.ndarray, x_px: float, y_px: float) -> float:
    """Size of one pixel on the court at this image position (the larger of the two directions)."""
    pts = np.array([[x_px, y_px], [x_px + 1.0, y_px], [x_px, y_px + 1.0]])
    m = apply_homography(pixel_to_metres, pts)
    return float(max(np.hypot(*(m[1] - m[0])), np.hypot(*(m[2] - m[0]))))


def call_ball(position_m: tuple[float, float], area: np.ndarray, uncertainty_m: float) -> LineCall:
    """In/out of a bounce at `position_m` for the polygon `area` (cv2.pointPolygonTest, FE-8)."""
    margin = float(cv2.pointPolygonTest(area.reshape(-1, 1, 2), (float(position_m[0]), float(position_m[1])), True))
    out = margin < -(BALL_RADIUS_M + uncertainty_m)
    close = abs(margin) <= max(uncertainty_m + BALL_RADIUS_M, CLOSE_CALL_M)
    return LineCall("out" if out else "in", margin, uncertainty_m, close)


def bounce_uncertainty(pixel_to_metres: np.ndarray, x_px: float, y_px: float, estimated: bool) -> float:
    px = PIXEL_ERROR_ESTIMATED if estimated else PIXEL_ERROR_DETECTED
    return px * metres_per_pixel(pixel_to_metres, x_px, y_px)


def half_of(position_m: tuple[float, float]) -> str:
    return "near" if position_m[1] < 0 else "far"


def behind_baseline(court_y: float, margin_m: float = 1.0) -> bool:
    """True when a player stands at or behind their baseline (they cannot be volleying a deep ball)."""
    return abs(court_y) >= HALF_LENGTH_M - margin_m
