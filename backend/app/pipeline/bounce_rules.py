"""Racket-hit detection and rule-based clean-up of the bounce model's output.

[CHANGE bounce-rules 2026-10-16] NEW FILE. Nothing in the existing pipeline was
removed: the CatBoost bounce model still runs in ball.py exactly as before.
This step runs afterwards (it needs players.parquet) and rewrites only the
`is_bounce` column of ball.parquet. The model's original ball.parquet is kept as
ball_model.parquet, so the previous behaviour can always be restored:
    python scripts/refine_bounces.py --match-id <id> --undo
or skipped entirely with `run_vision.py --no-bounce-rules`.

In a rally the ball bounces once between two racket hits. The model mixes up
hits and bounces and misses low-scoring far-side bounces, so:
  R1  reject a bounce that lands more than ~1 m outside the court (or has no court);
  R2  reject a bounce within ~0.27 s after a racket hit (that is the hit itself);
  R3  between two consecutive hits keep only the bounce with the highest score;
  R4  if there is no bounce between two hits, take the frame with the highest
      score (>= 0.15) on the half the ball was hit to.
Hits are found where the ball's image path turns around next to a player:
lowest point on screen next to the near player, highest next to the far player.
"""

from __future__ import annotations

import json
import logging
import shutil
from dataclasses import asdict, dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

from app.config import Settings
from app.contracts.court import DOUBLES_HALF_WIDTH_M, HALF_LENGTH_M, court_half
from app.contracts.tracks import read_track, write_track
from app.pipeline.court import homography_from_row
from app.pipeline.geometry import apply_homography
from app.storage import manifest_path, track_path

logger = logging.getLogger(__name__)

# --- hit detection
HIT_MIN_GAP_S = 0.5  # two hits are at least this far apart
HIT_PROMINENCE_WINDOW_S = 1.0  # how far left/right the turn-around is measured
NEAR_HIT_PROMINENCE_PX_720P = 30.0  # the ball must come down at least this much before a near hit
FAR_HIT_PROMINENCE_PX_720P = 20.0
NEAR_HIT_MAX_DIST = 0.8  # ball-to-box distance, in player box heights
FAR_HIT_MAX_DIST = 1.2  # the far player is small, so allow more
# A near bounce can also be the ball's lowest point on screen. After a hit the ball shoots up the
# screen (measured on matches 3 and 6: 39-261 px in 8 frames), after a near bounce it hardly
# rises (-12 to 21 px). A near hit needs this rise within NEAR_HIT_RISE_S; otherwise the real hit
# is searched in the frames that follow.
NEAR_HIT_MIN_RISE_PX_720P = 30.0
NEAR_HIT_RISE_S = 0.27
BOX_SIDE_MARGIN = 0.6  # racket reach beside the box, in box widths
BOX_TOP_MARGIN = 0.3  # racket reach above the head, in box heights
SMOOTH_FRAMES = 5
MAX_FILL_FRAMES = 8  # gaps up to this long are filled before looking for turn-arounds

# --- bounce rules
OUTSIDE_LENGTH_M = 1.0  # R1: allowed distance behind a baseline
OUTSIDE_WIDTH_M = 1.5  # R1: allowed distance beside a doubles sideline
AFTER_HIT_S = 0.27  # R2: 8 frames at 30 fps
GAP_FILL_MIN_PROB = 0.15  # R4
GAP_FILL_END_GUARD_S = 0.1  # R4: do not look right before the next hit

# [CHANGE gap-bounce+hits 2026-10-17] new settings
HIT_TRAVEL_S = 0.5  # same player twice in a row: keep the hit after which the ball travels furthest
NET_CROSS_MIN_KNOWN = 0.5  # only judge "did the ball cross the net" when the ball is known in this share of frames
HIT_MAX_JUMP_PX_720P = 80.0  # [CHANGE event-engine 2026-10-17] the ball travels to a hitter without jumps
NET_VOLLEY_ZONE_M = 4.0  # [CHANGE event-engine 2026-10-17] a player this close to the net can volley before the
#   ball passes the net line in the image, so the "crossed the net" check does not apply to their hits
HIT_APPROACH_S = 0.5  # [CHANGE event-engine 2026-10-17] ...checked over this last part before the hit
PATH_FIT_POINTS = 5  # R5: detections used for the incoming and the outgoing path
PATH_MIN_POINTS = 3  # R5: at least this many detections before the gap (and 2 after it)
PATH_MIN_GAP_FRAMES = 2  # R5: only gaps of at least this many missing frames
PATH_MAX_MISS_PX_720P = 30.0  # R5: the two paths must meet within this distance
PATH_MIN_NET_DIST_M = 1.0  # R5: an estimated bounce must be at least this far from the net
PATH_END_GUARD_S = 0.2  # R5: an estimated bounce comes at least this long before the next hit

BACKUP_NAME = "ball_model.parquet"  # the model's original ball track
REPORT_NAME = "bounce_report.json"
# Older reports stored ball.parquet's modification time here; only read for pre-v2 manifests.
LEGACY_MTIME_KEY = "ball_mtime_ns"


@dataclass(frozen=True)
class Hit:
    frame_idx: int
    side: str  # "near" | "far": the player who hit


@dataclass
class BounceReport:
    original: list[int] = field(default_factory=list)
    removed_outside: list[int] = field(default_factory=list)  # R1
    removed_after_hit: list[int] = field(default_factory=list)  # R2
    removed_duplicate: list[int] = field(default_factory=list)  # R3
    added: list[int] = field(default_factory=list)  # R4
    final: list[int] = field(default_factory=list)
    hits: list[dict] = field(default_factory=list)
    # [CHANGE gap-bounce+hits 2026-10-17] new fields
    added_from_path: list[int] = field(default_factory=list)  # R5
    hits_removed: list[dict] = field(default_factory=list)  # false hits dropped by clean_hits()


# ---------------------------------------------------------------- helpers


def _smoothed_track(ball: pd.DataFrame, rows: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    x = pd.Series(ball["x"].to_numpy(dtype=float)[rows]).interpolate(limit=MAX_FILL_FRAMES, limit_area="inside")
    y = pd.Series(ball["y"].to_numpy(dtype=float)[rows]).interpolate(limit=MAX_FILL_FRAMES, limit_area="inside")
    y = y.rolling(SMOOTH_FRAMES, center=True, min_periods=1).mean()
    return x.to_numpy(), y.to_numpy()


def _peaks(values: np.ndarray, min_gap: int, window: int, prominence: float) -> list[int]:
    """Indices of local maxima that rise at least `prominence` above the lowest point on both sides."""
    peaks: list[int] = []
    n = len(values)
    for i in range(n):
        v = values[i]
        if np.isnan(v):
            continue
        lo, hi = max(0, i - min_gap), min(n, i + min_gap + 1)
        if v < np.nanmax(values[lo:hi]) or (peaks and i - peaks[-1] < min_gap):
            continue
        left = values[max(0, i - window): i]
        right = values[i + 1: i + window + 1]
        if np.all(np.isnan(left)) or np.all(np.isnan(right)):
            continue
        if v - max(np.nanmin(left), np.nanmin(right)) >= prominence:
            peaks.append(i)
    return peaks


def _box_distance(row: pd.Series, x: float, y: float) -> float:
    """Distance from the ball to a player's box (with racket reach), in box heights; 0 = inside."""
    w, h = row["x2"] - row["x1"], row["y2"] - row["y1"]
    if h <= 0 or np.isnan(x) or np.isnan(y):
        return np.inf
    dx = max(row["x1"] - BOX_SIDE_MARGIN * w - x, 0.0, x - row["x2"] - BOX_SIDE_MARGIN * w)
    dy = max(row["y1"] - BOX_TOP_MARGIN * h - y, 0.0, y - row["y2"])
    return float(np.hypot(dx, dy) / h)


def ball_court_position(court_row: pd.Series | None, x: float, y: float) -> tuple[float, float] | None:
    if court_row is None or np.isnan(x) or np.isnan(y):
        return None
    to_m = homography_from_row(court_row)
    if to_m is None:
        return None
    cx, cy = apply_homography(to_m, np.array([[x, y]]))[0]
    return float(cx), float(cy)


def near_court(pos: tuple[float, float] | None) -> bool:
    """R1: a bounce must land on or close to the court."""
    if pos is None:
        return False
    return abs(pos[0]) <= DOUBLES_HALF_WIDTH_M + OUTSIDE_WIDTH_M and abs(pos[1]) <= HALF_LENGTH_M + OUTSIDE_LENGTH_M


# ---------------------------------------------------------------- hits


def _near_hit_frame(i: int, y: np.ndarray, min_gap: int, rise_frames: int, min_rise: float) -> int | None:
    """Index of the near hit for the turn-around at i: i itself if the ball then shoots up the screen,
    otherwise the lowest later ball position (within `min_gap` frames) that is followed by such a rise."""
    def rises(k: int) -> bool:
        after = y[k + 1: k + rise_frames + 1]
        return not np.isnan(y[k]) and not np.all(np.isnan(after)) and y[k] - np.nanmin(after) >= min_rise

    if rises(i):
        return i
    later = [k for k in range(i + 1, min(len(y), i + min_gap + 1)) if rises(k)]
    return max(later, key=lambda k: y[k]) if later else None


def detect_hits(
    ball: pd.DataFrame, players: pd.DataFrame, segment_ids: np.ndarray, fps: float, frame_height: int
) -> list[Hit]:
    """Racket hits: the ball's image path turns around next to a player, within one camera shot."""
    scale = frame_height / 720.0
    rise_frames = max(1, round(NEAR_HIT_RISE_S * fps))
    min_gap = max(1, round(HIT_MIN_GAP_S * fps))
    window = max(1, round(HIT_PROMINENCE_WINDOW_S * fps))
    by_half = {h: g.set_index("frame_idx") for h, g in players.groupby("court_half")}
    frame_idx = ball["frame_idx"].to_numpy()
    seg = segment_ids[frame_idx]
    hits: list[Hit] = []
    for s in np.unique(seg):
        rows = np.flatnonzero(seg == s)
        x, y = _smoothed_track(ball, rows)
        candidates = [(i, "near") for i in _peaks(y, min_gap, window, NEAR_HIT_PROMINENCE_PX_720P * scale)]
        candidates += [(i, "far") for i in _peaks(-y, min_gap, window, FAR_HIT_PROMINENCE_PX_720P * scale)]
        for i, half in sorted(candidates):
            if half == "near":
                i = _near_hit_frame(i, y, min_gap, rise_frames, NEAR_HIT_MIN_RISE_PX_720P * scale)
                if i is None:
                    continue
            f = int(frame_idx[rows[i]])
            box = by_half.get(half)
            if box is None or f not in box.index:
                continue
            limit = NEAR_HIT_MAX_DIST if half == "near" else FAR_HIT_MAX_DIST
            if _box_distance(box.loc[f], x[i], y[i]) < limit:
                hits.append(Hit(f, half))
    hits = sorted(set(hits), key=lambda h: h.frame_idx)
    # Moving a near hit later can bring it next to another hit; keep the first of such a pair.
    return [h for k, h in enumerate(hits) if k == 0 or h.frame_idx - hits[k - 1].frame_idx >= min_gap]


# [CHANGE gap-bounce+hits 2026-10-17] NEW FUNCTIONS: clean_hits() and path_bounce() with their helpers
def _full_smoothed_y(ball: pd.DataFrame) -> np.ndarray:
    return _smoothed_track(ball, np.arange(len(ball)))[1]


def _travel_after(hit: Hit, y: np.ndarray, row_of: dict[int, int], frames: int) -> float:
    """How far the ball moves towards the other side right after a hit (pixels)."""
    r = row_of[hit.frame_idx]
    after = y[r + 1: r + frames + 1]
    if np.isnan(y[r]) or np.all(np.isnan(after)):
        return -np.inf
    return float(np.nanmax(after) - y[r]) if hit.side == "far" else float(y[r] - np.nanmin(after))


def clean_hits(
    hits: list[Hit], ball: pd.DataFrame, court: pd.DataFrame, segment_ids: np.ndarray, fps: float,
    players: pd.DataFrame | None = None,  # [CHANGE event-engine 2026-10-17] new optional argument
) -> tuple[list[Hit], list[Hit]]:
    """Hits must alternate between the players, and the ball must cross the net in between.

    1. Same player twice in a row (in one camera shot): keep the hit after which the ball travels
       furthest towards the other side within HIT_TRAVEL_S; the other is a false turn-around.
    2. After a hit by one player, the next hit (by the other player) only counts if the ball went
       past the net line in the image in between - e.g. a ball that ends in the net has no next hit.
       Not judged when the ball is unknown in too many of those frames.
    3. [CHANGE event-engine 2026-10-17] ...and only if the ball got there without jumping: in the last
       HIT_APPROACH_S before the hit, no two consecutive detections further apart than
       HIT_MAX_JUMP_PX_720P per frame (after a point ends the tracker can jump to another ball,
       e.g. one a player picks up).
    Returns (kept hits, removed hits).
    """
    if not hits:
        return [], []
    y = _full_smoothed_y(ball)
    row_of = {int(f): r for r, f in enumerate(ball["frame_idx"])}
    travel = max(1, round(HIT_TRAVEL_S * fps))
    removed: list[Hit] = []

    kept: list[Hit] = []
    for h in hits:
        prev = kept[-1] if kept else None
        if prev and prev.side == h.side and segment_ids[prev.frame_idx] == segment_ids[h.frame_idx]:
            if _travel_after(h, y, row_of, travel) > _travel_after(prev, y, row_of, travel):
                removed.append(kept.pop())
                kept.append(h)
            else:
                removed.append(h)
            continue
        kept.append(h)

    net_y = court.set_index("frame_idx")[["net_y1", "net_y2"]].mean(axis=1)
    by_half = {h: g.set_index("frame_idx") for h, g in players.groupby("court_half")} if players is not None else {}

    def at_net(h: Hit) -> bool:  # [CHANGE event-engine 2026-10-17]
        g = by_half.get(h.side)
        if g is None or h.frame_idx not in g.index or pd.isna(g.at[h.frame_idx, "court_y"]):
            return False
        return abs(float(g.at[h.frame_idx, "court_y"])) <= NET_VOLLEY_ZONE_M

    result: list[Hit] = [kept[0]]
    for h in kept[1:]:
        prev = result[-1]
        if segment_ids[prev.frame_idx] != segment_ids[h.frame_idx] or prev.side == h.side:
            result.append(h)
            continue
        rows = list(range(row_of[prev.frame_idx] + 1, row_of[h.frame_idx]))
        frames = [int(ball.at[r, "frame_idx"]) for r in rows]
        ys = np.array([y[r] for r in rows], dtype=float)
        nets = net_y.reindex(frames).to_numpy(dtype=float)
        known = ~np.isnan(ys) & ~np.isnan(nets)
        if not rows or known.mean() < NET_CROSS_MIN_KNOWN or at_net(h):
            result.append(h)
            continue
        crossed = np.any(ys[known] > nets[known]) if prev.side == "far" else np.any(ys[known] < nets[known])
        approach = max(row_of[prev.frame_idx], row_of[h.frame_idx] - round(HIT_APPROACH_S * fps))
        if crossed and _continuous(ball, approach, row_of[h.frame_idx]):
            result.append(h)
        else:
            removed.append(h)
    return result, sorted(removed, key=lambda h: h.frame_idx)


def _continuous(ball: pd.DataFrame, r0: int, r1: int, frame_height: int = 720) -> bool:
    """[CHANGE event-engine 2026-10-17] No jump between consecutive detections in rows r0..r1."""
    seg = ball.iloc[r0: r1 + 1]
    seg = seg[seg["visible"] & seg["x"].notna()]
    if len(seg) < 2:
        return True
    f = seg["frame_idx"].to_numpy(dtype=float)
    step = np.hypot(np.diff(seg["x"].to_numpy(dtype=float)), np.diff(seg["y"].to_numpy(dtype=float))) / np.diff(f)
    return bool(np.all(step <= HIT_MAX_JUMP_PX_720P * frame_height / 720.0))


def _fit_line(t: np.ndarray, v: np.ndarray) -> tuple[float, float]:
    slope, intercept = np.polyfit(t, v, 1)
    return float(slope), float(intercept)


def path_bounces(ball: pd.DataFrame, lo: int, hi: int, frame_height: int) -> list[tuple[float, int, float, float]]:
    """R5 candidates: a bounce estimated inside each run of missing detections between rows lo and hi.

    For every run of at least PATH_MIN_GAP_FRAMES missing frames, straight lines are fitted to the
    last PATH_FIT_POINTS detections before the run and the first ones after it (x and y against
    time). The candidate is the frame in the run where the two paths come closest, kept when they
    meet within PATH_MAX_MISS_PX_720P. Returns (miss in px, row, x, y), best first.
    """
    vis = ball["visible"].to_numpy(dtype=bool)
    x = ball["x"].to_numpy(dtype=float)
    y = ball["y"].to_numpy(dtype=float)
    seen = vis & ~np.isnan(x)
    runs, run_start = [], None
    for r in range(lo, hi + 1):
        missing = r < hi and not seen[r]
        if missing and run_start is None:
            run_start = r
        if not missing and run_start is not None:
            if r - run_start >= PATH_MIN_GAP_FRAMES:
                runs.append((run_start, r))  # missing rows are a .. b-1
            run_start = None
    out = []
    for a, b in runs:
        before = [r for r in range(lo, a) if seen[r]][-PATH_FIT_POINTS:]
        after = [r for r in range(b, hi + 1) if seen[r]][:PATH_FIT_POINTS]
        if len(before) < PATH_MIN_POINTS or len(after) < 2:
            continue
        lines = []
        for rs in (before, after):
            t = np.array(rs, dtype=float)
            lines.append((_fit_line(t, x[rs]), _fit_line(t, y[rs])))
        best = None
        for r in range(a, b):
            (ax, ay), (bx, by) = [(sx * r + ix, sy * r + iy) for (sx, ix), (sy, iy) in lines]
            d = float(np.hypot(ax - bx, ay - by))
            if best is None or d < best[0]:
                best = (d, r, (ax + bx) / 2, (ay + by) / 2)
        if best is not None and best[0] <= PATH_MAX_MISS_PX_720P * frame_height / 720.0:
            out.append(best)
    return sorted(out)


# ---------------------------------------------------------------- bounce rules


def refine_bounces(
    ball: pd.DataFrame,
    court: pd.DataFrame,
    players: pd.DataFrame,
    segment_ids: np.ndarray,
    fps: float,
    frame_height: int,
) -> tuple[pd.DataFrame, BounceReport]:
    """Apply R1-R5 to the model's bounces. Returns the new ball track and what changed."""
    ball = ball.reset_index(drop=True)
    court_by = court.set_index("frame_idx")
    pos_by_row = {}

    def pos(r: int) -> tuple[float, float] | None:
        if r not in pos_by_row:
            f = int(ball.at[r, "frame_idx"])
            row = court_by.loc[f] if f in court_by.index else None
            pos_by_row[r] = ball_court_position(row, ball.at[r, "x"], ball.at[r, "y"])
        return pos_by_row[r]

    row_of = {int(f): r for r, f in enumerate(ball["frame_idx"])}
    prob = ball["bounce_prob"].fillna(0.0).to_numpy()
    report = BounceReport(original=[int(f) for f in ball.loc[ball["is_bounce"], "frame_idx"]])
    hits = detect_hits(ball, players, segment_ids, fps, frame_height)
    # [CHANGE gap-bounce+hits 2026-10-17] added: drop false hits (same player twice, ball never crossed the net)
    # [CHANGE event-engine 2026-10-17] previous line, kept for reference:
    # hits, removed_hits = clean_hits(hits, ball, court, segment_ids, fps)
    hits, removed_hits = clean_hits(hits, ball, court, segment_ids, fps, players)
    report.hits_removed = [asdict(h) for h in removed_hits]
    report.hits = [asdict(h) for h in hits]
    after_hit = round(AFTER_HIT_S * fps)
    end_guard = max(1, round(GAP_FILL_END_GUARD_S * fps))

    kept = []
    for f in report.original:
        if not near_court(pos(row_of[f])):
            report.removed_outside.append(f)
        elif any(0 <= f - h.frame_idx <= after_hit and segment_ids[h.frame_idx] == segment_ids[f] for h in hits):
            report.removed_after_hit.append(f)
        else:
            kept.append(f)

    final = set(kept)
    for h1, h2 in zip(hits[:-1], hits[1:], strict=True):
        if segment_ids[h1.frame_idx] != segment_ids[h2.frame_idx]:
            continue
        between = [f for f in kept if h1.frame_idx < f < h2.frame_idx]
        if len(between) > 1:  # R3
            best = max(between, key=lambda f: prob[row_of[f]])
            for f in between:
                if f != best:
                    final.discard(f)
                    report.removed_duplicate.append(f)
        elif not between:  # R4
            target = "far" if h1.side == "near" else "near"
            lo, hi = h1.frame_idx + after_hit + 1, h2.frame_idx - end_guard
            options = [
                f for f in range(lo, hi)
                if f in row_of and prob[row_of[f]] >= GAP_FILL_MIN_PROB
                and near_court(pos(row_of[f])) and court_half(pos(row_of[f])[1]) == target
            ]
            if options:
                best = max(options, key=lambda f: prob[row_of[f]])
                final.add(best)
                report.added.append(best)

    # [CHANGE gap-bounce+hits 2026-10-17] added: R5 - a shot that still has no bounce gets one from the
    # ball's path across the gap where the ball was lost (only on the half the ball was hit to).
    estimated: dict[int, tuple[float, float]] = {}
    for h1, h2 in zip(hits[:-1], hits[1:], strict=True):
        if segment_ids[h1.frame_idx] != segment_ids[h2.frame_idx]:
            continue
        if any(h1.frame_idx < f < h2.frame_idx for f in final):
            continue
        target = "far" if h1.side == "near" else "near"
        last_row = row_of[h2.frame_idx] - round(PATH_END_GUARD_S * fps)
        for _, r, bx, by in path_bounces(ball, row_of[h1.frame_idx] + 1, row_of[h2.frame_idx], frame_height):
            if r > last_row:
                continue
            f = int(ball.at[r, "frame_idx"])
            row = court_by.loc[f] if f in court_by.index else None
            where = ball_court_position(row, bx, by)
            if near_court(where) and court_half(where[1]) == target and abs(where[1]) >= PATH_MIN_NET_DIST_M:
                final.add(f)
                estimated[f] = (bx, by)
                report.added_from_path.append(f)
                break

    out = ball.copy()
    out["is_bounce"] = out["frame_idx"].isin(final)
    for f, (bx, by) in estimated.items():  # [CHANGE gap-bounce+hits 2026-10-17] estimated bounce position
        r = row_of[f]
        if np.isnan(out.at[r, "x"]) or not out.at[r, "visible"]:
            out.loc[r, ["x", "y"]] = np.float32(bx), np.float32(by)
            out.at[r, "interpolated"] = True
    report.final = sorted(final)
    return out, report


# ---------------------------------------------------------------- files


def _backup_path(settings: Settings, match_id: int) -> Path:
    return track_path(settings.data_dir, match_id, "ball").with_name(BACKUP_NAME)


def _report_path(settings: Settings, match_id: int) -> Path:
    return track_path(settings.data_dir, match_id, "ball").with_name(REPORT_NAME)


def _backup_is_current(settings: Settings, match_id: int) -> bool:
    """True when ball_model.parquet already holds the model output behind the current ball.parquet.

    [CHANGE orchestrator 2026-12-01] Decided from the manifest instead of file modification times:
    the backup is taken at the start of every bounce-rules run, so it is current exactly when the
    last bounce-rules run started after the ball stage last finished. A ball stage re-run after
    that wrote new model output, which must become the new backup.
    """
    from app.contracts.manifest import StageName
    from app.pipeline.stages import load_match_manifest

    if not _backup_path(settings, match_id).exists():
        return False
    stages = load_match_manifest(settings, match_id).stages
    rules, ball = stages.get(StageName.BOUNCE_RULES), stages.get(StageName.BALL)
    if rules is None:
        # Manifests from before the BOUNCE_RULES stage existed: fall back to the old mtime record.
        report_path = _report_path(settings, match_id)
        last = json.loads(report_path.read_text()).get(LEGACY_MTIME_KEY) if report_path.exists() else None
        return last == track_path(settings.data_dir, match_id, "ball").stat().st_mtime_ns
    if rules.started_at is None:
        return False
    # No recorded ball stage (tracks imported or written directly): nothing can have replaced
    # ball.parquet since the backup was taken.
    if ball is None or ball.finished_at is None:
        return True
    return rules.started_at >= ball.finished_at


def refine_match(settings: Settings, match_id: int) -> BounceReport:
    """Refine ball.parquet of a match in place, keeping the model's version as ball_model.parquet.

    Recorded in the manifest as the BOUNCE_RULES stage (refinement 2).
    """
    from app.contracts.manifest import StageName
    from app.pipeline.stages import load_match_manifest, record_step

    ball_path = track_path(settings.data_dir, match_id, "ball")
    backup, report_path = _backup_path(settings, match_id), _report_path(settings, match_id)
    if not _backup_is_current(settings, match_id):
        shutil.copy2(ball_path, backup)

    with record_step(settings, match_id, StageName.BOUNCE_RULES, output=REPORT_NAME):
        model_ball = read_track(backup, "ball")
        court = read_track(track_path(settings.data_dir, match_id, "court"), "court")
        players = read_track(track_path(settings.data_dir, match_id, "players"), "players")
        frames = read_track(track_path(settings.data_dir, match_id, "frames"), "frames")
        video = load_match_manifest(settings, match_id).video
        refined, report = refine_bounces(model_ball, court, players, frames["segment_id"].to_numpy(), video.fps,
                                         video.height)
        write_track(refined, ball_path, "ball")
        report_path.write_text(json.dumps(asdict(report), indent=1))
    # [CHANGE gap-bounce+hits 2026-10-17] previous log line, kept for reference:
    # logger.info(
    #     "match %s: bounces %d -> %d (R1 outside -%d, R2 after hit -%d, R3 duplicate -%d, R4 added +%d), %d hits",
    #     match_id, len(report.original), len(report.final), len(report.removed_outside),
    #     len(report.removed_after_hit), len(report.removed_duplicate), len(report.added), len(report.hits),
    # )
    logger.info(
        "match %s: bounces %d -> %d (R1 outside -%d, R2 after hit -%d, R3 duplicate -%d, R4 added +%d, "
        "R5 from path +%d), %d hits (%d false hits dropped)",
        match_id, len(report.original), len(report.final), len(report.removed_outside),
        len(report.removed_after_hit), len(report.removed_duplicate), len(report.added),
        len(report.added_from_path), len(report.hits), len(report.hits_removed),
    )
    return report


def undo_match(settings: Settings, match_id: int) -> bool:
    """Restore the model's original ball.parquet. Returns False if there is nothing to restore.

    The BOUNCE_RULES stage is removed from the manifest, so the next refine_match takes the
    restored file as the model output and the orchestrator knows the rules must run again.
    """
    from app.contracts.manifest import StageName, save_manifest
    from app.pipeline.stages import load_match_manifest

    backup = _backup_path(settings, match_id)
    if not backup.exists():
        return False
    shutil.copy2(backup, track_path(settings.data_dir, match_id, "ball"))
    _report_path(settings, match_id).unlink(missing_ok=True)
    manifest = load_match_manifest(settings, match_id)
    if manifest.stages.pop(StageName.BOUNCE_RULES, None) is not None:
        save_manifest(manifest, manifest_path(settings.data_dir, match_id))
    return True
