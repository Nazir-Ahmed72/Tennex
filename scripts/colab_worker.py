"""Process the matches the PC has sent to Google Colab (colab mode, docs/processing.md).

Run on Colab from notebooks/colab_runner.ipynb (it sets everything up). By hand, in Colab:
    !python scripts/colab_worker.py --exchange /content/drive/MyDrive/Tennex_gpu

It keeps looking for new jobs in <exchange>/jobs/ every 30 s and processes them one by one,
until you stop the cell. --once processes the oldest ready job (if any) and exits.
It never touches the database: the PC's sync agent imports the results.
"""

import argparse
import logging
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.colab_worker import new_session_id, run_forever, run_once  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--exchange", type=Path, required=True, help="the Drive exchange folder (Tennex_gpu)")
    parser.add_argument("--once", action="store_true", help="process at most one job, then stop")
    args = parser.parse_args(argv)

    if not (args.exchange / "models").is_dir():
        print(f"{args.exchange}/models not found: is Google Drive mounted and the folder set up?", file=sys.stderr)
        return 1
    setup_logging("INFO")
    logging.getLogger("app").setLevel(logging.INFO)
    try:
        if args.once:
            done = run_once(args.exchange, new_session_id())
            print("No job was ready." if done is None else f"Job {done.job_id}: {'ok' if done.ok else done.error}")
        else:
            run_forever(args.exchange)
    except KeyboardInterrupt:
        print("Stopped. Run the cell again to continue; unfinished work resumes where it stopped.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
