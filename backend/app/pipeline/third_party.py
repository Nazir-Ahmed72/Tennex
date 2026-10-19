"""Access to the cloned reference repositories in third_party/.

The model code and its pre/post-processing come from yastrebksv/TennisProject,
which has no licence file, so it is imported from a local clone instead of
being copied into this repository. Clone it once with:

    git clone https://github.com/yastrebksv/TennisProject.git third_party/TennisProject
    git -C third_party/TennisProject checkout b7552e955253c008c7612298cb40694682a74ef9
"""

from __future__ import annotations

import sys

from app.config import REPO_ROOT

TENNIS_PROJECT_DIR = REPO_ROOT / "third_party" / "TennisProject"
TENNIS_PROJECT_COMMIT = "b7552e955253c008c7612298cb40694682a74ef9"


def use_tennis_project() -> None:
    """Put TennisProject on sys.path so its modules (tracknet, bounce_detector, ...) can be imported."""
    if not TENNIS_PROJECT_DIR.is_dir():
        raise FileNotFoundError(
            f"{TENNIS_PROJECT_DIR} not found. Clone it with:\n"
            f"  git clone https://github.com/yastrebksv/TennisProject.git third_party/TennisProject\n"
            f"  git -C third_party/TennisProject checkout {TENNIS_PROJECT_COMMIT}"
        )
    path = str(TENNIS_PROJECT_DIR)
    if path not in sys.path:
        sys.path.insert(0, path)
