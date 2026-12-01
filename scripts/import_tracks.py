"""Import a match processed on Colab (or another machine) into the app.

1. Upload the match video in the app (this creates the match; note its id).
2. Process it on Colab (notebooks/colab_vision.ipynb, then the events notebook) and copy the
   resulting data/tracks/<colab id>/ folder to this machine.
3. From the repository root:
       .venv\\Scripts\\python scripts\\import_tracks.py --match-id 7 --from C:\\Downloads\\tracks\\3

Every track is validated with read_track, the results are renumbered to the match, copied into
data/tracks/<match id>/ (existing files there are moved to data/orphans/) and loaded into the
database. The match is then shown as completed.
"""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402
from app.importer import TrackImportError, import_match  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match-id", type=int, required=True, help="the match id in this app")
    parser.add_argument("--from", dest="source", type=Path, required=True, help="the data/tracks/<id> folder")
    args = parser.parse_args(argv)

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_dir)
    try:
        with get_session_factory()() as db:
            summary = import_match(settings, db, args.match_id, args.source)
    except (TrackImportError, FileNotFoundError) as exc:
        print(f"Not imported: {exc}", file=sys.stderr)
        return 1
    print(f"Imported match {summary.match_id}: {summary.events} events, {summary.states} score states")
    for warning in summary.warnings:
        print(f"Warning: {warning}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
