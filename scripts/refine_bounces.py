"""[CHANGE bounce-rules 2026-10-16] NEW FILE.

Apply (or undo) the bounce rules on a match that has already been processed,
without running any model again. Needs ball, court and players tracks.

Usage (from the repository root):
    .venv-vision\\Scripts\\python scripts\\refine_bounces.py --match-id 3
    .venv-vision\\Scripts\\python scripts\\refine_bounces.py --match-id 3 --undo   # back to the model's bounces

Writes data/tracks/<id>/ball.parquet (refined), keeps the model's version in
ball_model.parquet, and lists every change in bounce_report.json.
"""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402
from app.pipeline.bounce_rules import refine_match, undo_match  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match-id", type=int, required=True)
    parser.add_argument("--undo", action="store_true", help="restore the bounce model's original output")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_dir)
    if args.undo:
        print("restored the model's bounces" if undo_match(settings, args.match_id) else "nothing to undo")
        return
    r = refine_match(settings, args.match_id)
    print(f"hits found: {len(r.hits)}")
    print(f"bounces: {len(r.original)} -> {len(r.final)}")
    print(f"  R1 removed (outside the court):   {r.removed_outside}")
    print(f"  R2 removed (right after a hit):   {r.removed_after_hit}")
    print(f"  R3 removed (2nd bounce in a shot): {r.removed_duplicate}")
    print(f"  R4 added (missing bounce):        {r.added}")
    # [CHANGE gap-bounce+hits 2026-10-17] new output lines
    print(f"  R5 added (from the ball's path):  {r.added_from_path}")
    print(f"false hits dropped: {[(h['frame_idx'], h['side']) for h in r.hits_removed]}")
    print(f"final bounces: {r.final}")


if __name__ == "__main__":
    main()
