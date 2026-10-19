"""Run the vision stack (Modules 1-4) on a video and write the Parquet tracks.

Needs the vision environment (.venv-vision, see backend/requirements-vision.txt)
and the TennisProject clone in third_party/.

Usage (from the repository root):
    .venv-vision\\Scripts\\python scripts\\run_vision.py --match-id 1 --video data\\clips\\video1_10s_720p.mp4
    .venv-vision\\Scripts\\python scripts\\run_vision.py --match-id 1 --stages court players --force

Running the same command again resumes: finished stages and chunks are skipped.
Output: data/tracks/<match_id>/{frames,ball,court,players}.parquet and manifest.json.
"""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.contracts.manifest import StageName  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402
from app.pipeline.stages import DEFAULT_CHUNK_SIZE  # noqa: E402
from app.pipeline.vision import VISION_STAGES, run_vision  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match-id", type=int, required=True)
    parser.add_argument("--video", type=Path, help="video to ingest (omit to reuse the one already ingested)")
    parser.add_argument("--stages", nargs="+", choices=[s.value for s in VISION_STAGES],
                        default=[s.value for s in VISION_STAGES])
    parser.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    parser.add_argument("--force", action="store_true", help="redo the stages even if they are finished")
    # [CHANGE bounce-rules 2026-10-16] new option; without it the bounce rules run after the players stage
    parser.add_argument("--no-bounce-rules", action="store_true",
                        help="keep the bounce model's raw output (previous behaviour)")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_dir)
    # [CHANGE bounce-rules 2026-10-16] previous call, kept for reference:
    # run_vision(settings, args.match_id, args.video, [StageName(s) for s in args.stages],
    #            chunk_size=args.chunk_size, force=args.force)
    run_vision(settings, args.match_id, args.video, [StageName(s) for s in args.stages],
               chunk_size=args.chunk_size, force=args.force, bounce_rules=not args.no_bounce_rules)


if __name__ == "__main__":
    main()
