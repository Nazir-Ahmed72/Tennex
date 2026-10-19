"""Court coordinate system and fixed court geometry (ITF dimensions, metres).

Court coordinates ("court_x", "court_y"):
  * origin (0, 0) = centre of the net, on the ground;
  * x runs across the court, positive to the RIGHT as seen from the camera;
  * y runs along the court, positive AWAY from the camera (towards the far baseline);
  * near baseline y = -11.885, far baseline y = +11.885.

Pixel coordinates have their origin at the top-left of the frame, x to the right, y down.
"""

from __future__ import annotations

HALF_LENGTH_M = 11.885  # net to baseline (court length 23.77 m)
SINGLES_HALF_WIDTH_M = 4.115  # singles width 8.23 m
DOUBLES_HALF_WIDTH_M = 5.485  # doubles width 10.97 m
SERVICE_LINE_Y_M = 6.40  # net to service line
NET_POST_X_M = 6.40  # posts stand 0.914 m outside the doubles sidelines
NET_HEIGHT_CENTRE_M = 0.914
NET_HEIGHT_POST_M = 1.07

# The 14 keypoints in the order produced by TennisCourtDetector (court_reference.py),
# with their position in court coordinates. "far" is the top of the broadcast image.
# tests/test_pipeline_vision.py checks this order against the TennisProject clone.
KEYPOINTS_M: tuple[tuple[str, float, float], ...] = (
    ("far_baseline_left_doubles", -DOUBLES_HALF_WIDTH_M, HALF_LENGTH_M),
    ("far_baseline_right_doubles", DOUBLES_HALF_WIDTH_M, HALF_LENGTH_M),
    ("near_baseline_left_doubles", -DOUBLES_HALF_WIDTH_M, -HALF_LENGTH_M),
    ("near_baseline_right_doubles", DOUBLES_HALF_WIDTH_M, -HALF_LENGTH_M),
    ("far_baseline_left_singles", -SINGLES_HALF_WIDTH_M, HALF_LENGTH_M),
    ("near_baseline_left_singles", -SINGLES_HALF_WIDTH_M, -HALF_LENGTH_M),
    ("far_baseline_right_singles", SINGLES_HALF_WIDTH_M, HALF_LENGTH_M),
    ("near_baseline_right_singles", SINGLES_HALF_WIDTH_M, -HALF_LENGTH_M),
    ("far_service_left", -SINGLES_HALF_WIDTH_M, SERVICE_LINE_Y_M),
    ("far_service_right", SINGLES_HALF_WIDTH_M, SERVICE_LINE_Y_M),
    ("near_service_left", -SINGLES_HALF_WIDTH_M, -SERVICE_LINE_Y_M),
    ("near_service_right", SINGLES_HALF_WIDTH_M, -SERVICE_LINE_Y_M),
    ("far_service_centre", 0.0, SERVICE_LINE_Y_M),
    ("near_service_centre", 0.0, -SERVICE_LINE_Y_M),
)
NUM_KEYPOINTS = len(KEYPOINTS_M)


def _rectangle(half_width: float) -> tuple[tuple[float, float], ...]:
    # Counter-clockwise, starting at the near-left corner.
    return (
        (-half_width, -HALF_LENGTH_M),
        (half_width, -HALF_LENGTH_M),
        (half_width, HALF_LENGTH_M),
        (-half_width, HALF_LENGTH_M),
    )


# Singles is used for in/out decisions; doubles is the outer painted boundary.
SINGLES_POLYGON_M = _rectangle(SINGLES_HALF_WIDTH_M)
DOUBLES_POLYGON_M = _rectangle(DOUBLES_HALF_WIDTH_M)


def court_half(court_y: float) -> str:
    """"near" for the camera side of the net, "far" for the other side."""
    return "near" if court_y < 0 else "far"
