"""Modules 6 + 5: detect match events and keep the score for a processed match.

Needs the vision tracks (run_vision.py) of the match. Writes, in data/tracks/<match_id>/:
    events.jsonl          accepted events (contracts/events.py)
    gate_rejections.jsonl candidates refused by the gatekeeper, with measured values
    game_states.jsonl     the score after every change (contracts/game_state.py)

Usage (from the repository root):
    .venv\\Scripts\\python scripts\\run_events.py --match-id 6
    .venv\\Scripts\\python scripts\\run_events.py --match-id 6 --best-of 5
"""

import argparse
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.logging_config import setup_logging  # noqa: E402
from app.pipeline.event_engine import run_events  # noqa: E402
from app.pipeline.scoring import MatchRules, ScoreKeeper  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match-id", type=int, required=True)
    parser.add_argument("--best-of", type=int, choices=[3, 5], default=3)
    parser.add_argument("--final-set-tiebreak", type=int, choices=[7, 10], default=7,
                        help="points needed in a final-set tiebreak (10 = match tiebreak)")
    args = parser.parse_args()

    settings = get_settings()
    setup_logging(settings.log_level, settings.log_dir)
    rules = MatchRules(best_of=args.best_of, final_set_tiebreak_points=args.final_set_tiebreak)
    engine = run_events(settings, args.match_id, ScoreKeeper(args.match_id, rules=rules))

    fps = engine.tracks.fps
    print(f"points found: {len(engine.points)}")
    for n, p in enumerate(engine.points, start=1):
        first, last = p.shots[0].hit.frame_idx, p.shots[-1].hit.frame_idx
        print(f"  point {n}: frames {first}-{last} ({first / fps:.1f}-{last / fps:.1f} s), {len(p.shots)} hits"
              + (f"  [{'; '.join(p.notes)}]" if p.notes else ""))
    print(f"events accepted: {len(engine.events)}")
    for e in engine.events:
        who = f"player {e.player_id}" if e.player_id else ""
        win = f" -> point to player {e.point_winner}" if e.ends_point else ""
        print(f"  {e.t_ms / 1000:7.2f} s  frame {e.frame_idx:5d}  {e.type.value:15s} {who}{win}  {e.details}")
    print(f"rejected by the gatekeeper: {len(engine.rejections)}")
    for r in engine.rejections:
        print(f"  frame {r.frame_idx}: {r.candidate_type.value} failed {r.failed_checks} {r.measurements}")
    if engine.inferred_bounces:
        print(f"bounces inferred (ball returned from the baseline, bounce not seen): {len(engine.inferred_bounces)}")
    print(f"score: {engine.keeper.score_text()}")


if __name__ == "__main__":
    main()
