"""Process one queued match: Modules 1-6, progress and results into the database.

Started by the API for the oldest queued job (one at a time). It can also be run by hand, e.g.
to retry a failed match, from the repository root:
    .venv-vision\\Scripts\\python scripts\\worker.py --match-id 3

Needs the vision environment and the same .env as the API (DATABASE_URL, DATA_DIR). When it
finishes it starts the next queued job (use --no-next to stop after this one).
Exit code 0 = completed, 1 = failed (the reason is stored on the job and the match).
"""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402
from app.worker import process_match  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match-id", type=int, required=True)
    parser.add_argument("--no-next", action="store_true", help="do not start the next queued job afterwards")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_dir)
    ok = process_match(settings, get_session_factory(), args.match_id, start_next=not args.no_next)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
