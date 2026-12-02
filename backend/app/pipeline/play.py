"""Play / non-play classification of camera shots (Phase 5, refinement 3; FR17.10, TS-10).

A broadcast mixes the live match with replays, slow motion, player close-ups and crowd shots.
Ball and player trackers still produce output there (often wrong), and the event engine would
turn it into false points. This step marks every frame of a camera shot (segment between two
cuts) as play or not, from two things the earlier stages already know:

  - the court is visible: a detected (not held) valid court in at least PLAY_MIN_COURT_RATIO of
    the shot's frames. Held rows are left out: they cover gaps, they are not evidence of a court.
  - both players are on court: a row for player 1 and player 2 in at least PLAY_MIN_PLAYERS_RATIO
    of the shot's frames.
  - the shot lasts at least PLAY_MIN_DURATION_S (guards against one-frame flashes and transitions).
    It was 3 s (the brief's value) until 2026-12-02: on the US Open final video that rule wrongly
    dropped the match point, a 2.6 s main-camera shot with court and both players in 100% of its
    frames, while the court and player checks alone separated all 49 shots correctly
    (play 96-100%, non-play 0%).

The result is written into frames.parquet's is_play column and recorded as the PLAY stage of the
manifest. The event engine ignores hits and bounces in frames where is_play is False.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

import numpy as np
import pandas as pd

from app.config import Settings
from app.contracts.tracks import read_track, write_track
from app.storage import track_path

logger = logging.getLogger(__name__)

PLAY_MIN_COURT_RATIO = 0.80  # share of a shot's frames with a detected, valid court
PLAY_MIN_PLAYERS_RATIO = 0.70  # share of a shot's frames with both players found
PLAY_MIN_DURATION_S = 1.0  # shorter shots are never play (was 3.0, see the module docstring)


@dataclass(frozen=True)
class ShotStats:
    """What the decision for one camera shot was based on (logged, and handy in tests)."""

    segment_id: int
    frames: int
    court_ratio: float
    players_ratio: float
    is_play: bool


def shot_stats(frames: pd.DataFrame, court: pd.DataFrame, players: pd.DataFrame, fps: float) -> list[ShotStats]:
    """The play decision for every camera shot of the match, in order."""
    n = len(frames)
    court_ok = np.zeros(n, dtype=bool)
    detected = court["valid"].to_numpy(dtype=bool) & ~court["held"].to_numpy(dtype=bool)
    court_ok[court["frame_idx"].to_numpy()[detected]] = True

    both = np.zeros(n, dtype=bool)
    per_frame = players.groupby("frame_idx")["player_id"].nunique()
    both[per_frame.index[per_frame.to_numpy() >= 2].to_numpy()] = True

    seg = frames["segment_id"].to_numpy()
    out = []
    for s in np.unique(seg):
        mask = seg == s
        count = int(mask.sum())
        court_ratio = float(court_ok[mask].mean())
        players_ratio = float(both[mask].mean())
        is_play = (
            count / fps >= PLAY_MIN_DURATION_S
            and court_ratio >= PLAY_MIN_COURT_RATIO
            and players_ratio >= PLAY_MIN_PLAYERS_RATIO
        )
        out.append(ShotStats(int(s), count, court_ratio, players_ratio, is_play))
    return out


def classify_play(frames: pd.DataFrame, court: pd.DataFrame, players: pd.DataFrame, fps: float) -> pd.DataFrame:
    """frames with is_play set for every frame from its camera shot's decision."""
    decisions = {s.segment_id: s.is_play for s in shot_stats(frames, court, players, fps)}
    out = frames.copy()
    out["is_play"] = out["segment_id"].map(decisions).astype(bool)
    return out


def mark_play(settings: Settings, match_id: int) -> list[ShotStats]:
    """Classify a processed match and rewrite frames.parquet; recorded as the PLAY manifest stage."""
    from app.contracts.manifest import StageName
    from app.pipeline.stages import load_match_manifest, record_step

    d = settings.data_dir
    frames_file = track_path(d, match_id, "frames")
    with record_step(settings, match_id, StageName.PLAY, output=frames_file.name):
        fps = load_match_manifest(settings, match_id).video.fps
        frames = read_track(frames_file, "frames")
        court = read_track(track_path(d, match_id, "court"), "court")
        players = read_track(track_path(d, match_id, "players"), "players")
        stats = shot_stats(frames, court, players, fps)
        write_track(classify_play(frames, court, players, fps), frames_file, "frames")
    play = [s for s in stats if s.is_play]
    share = sum(s.frames for s in play) / max(1, sum(s.frames for s in stats))
    logger.info("match %s: %d of %d camera shots are play (%.0f%% of frames)", match_id, len(play), len(stats),
                100 * share)
    return stats
