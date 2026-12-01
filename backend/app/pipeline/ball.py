"""Module 2: ball tracking (TrackNet) and bounce detection (CatBoost).

Per chunk, TrackNet sees three consecutive frames and returns a heatmap; the
ball position is taken with TennisProject's own post-processing. A 3-frame
window never spans a camera cut, so the first two frames of every shot have no
detection. After all chunks are merged, `finalize_ball_track` fills short gaps,
computes velocities and runs the bounce model, one camera segment at a time.

The model code and weights come from yastrebksv/TennisProject (third_party/).
"""

from __future__ import annotations

import logging
from collections import deque
from pathlib import Path

import cv2
import numpy as np
import pandas as pd

from app.contracts.manifest import ModelInfo
from app.pipeline.third_party import TENNIS_PROJECT_COMMIT, use_tennis_project
from app.pipeline.video import FrameReader, frame_times_ms, read_frames

logger = logging.getLogger(__name__)

BALL_MODEL = ModelInfo(name="TrackNet (TennisProject)", weights="ball_track_model.pt", version=TENNIS_PROJECT_COMMIT)
BOUNCE_WEIGHTS = "bounce_model.cbm"

MODEL_WIDTH, MODEL_HEIGHT = 640, 360  # TrackNet input/output size
MAX_JUMP_MODEL_PX = 40  # TennisProject's outlier distance (80 px at 1280x720), in model pixels
# Frames per TrackNet call on a GPU (speed fix 3). Each frame's output is about 240 MB of GPU
# memory, so 8 fits a 16 GB T4 with room to spare; on a CPU frames go one at a time.
BALL_BATCH_SIZE_GPU = 8
MAX_INTERP_GAP = 4  # longest run of missing frames filled by linear interpolation
BOUNCE_THRESHOLD = 0.45  # TennisProject's threshold on the CatBoost output
# [CHANGE jump-filter 2026-10-17] new settings for remove_jumps()
JUMP_LINK_PX_720P = 80.0  # the ball moves less than this per frame (scaled to the frame height)
JUMP_PIECE_GAP = 2  # detections at most this many frames apart (and linked) form one piece of path
JUMP_MAX_RUN = 3  # pieces of at most this many detections can be dropped as a wrong object
JUMP_MAX_JUDGE_GAP = 8  # how far (frames) the trusted path is followed across a wrong piece


class BallTracker:
    """TrackNet inference over a frame range, streaming frames from the video."""

    def __init__(self, weights: Path, device: str):
        if not weights.exists():
            raise FileNotFoundError(f"Ball model weights not found: {weights}")
        use_tennis_project()
        import torch
        from ball_detector import BallDetector

        self._torch = torch
        self.device = device
        self.detector = BallDetector(str(weights), device)

    def batch_size(self) -> int:
        """Frames per model call: batching only pays off on a GPU (speed fix 3)."""
        return BALL_BATCH_SIZE_GPU if str(self.device).startswith("cuda") else 1

    @staticmethod
    def _model_input(window: deque) -> np.ndarray:
        # Same input as TennisProject: current, previous, pre-previous frame stacked on channels.
        imgs = np.concatenate((window[2], window[1], window[0]), axis=2).astype(np.float32) / 255.0
        return np.rollaxis(imgs, 2, 0)  # (9, 360, 640)

    def _infer(self, inputs: list[np.ndarray]) -> np.ndarray:
        """Heatmap classes 0..255, shape (len(inputs), 360, 640), from one model call per batch.

        If the GPU runs out of memory the batch is split in halves, so a smaller GPU still works.
        """
        torch = self._torch
        try:
            with torch.inference_mode():
                out = self.detector.model(torch.from_numpy(np.stack(inputs)).to(self.device))
                return out.argmax(dim=1).cpu().numpy()
        except torch.cuda.OutOfMemoryError:
            if len(inputs) == 1:
                raise
            torch.cuda.empty_cache()
            half = len(inputs) // 2
            logger.warning("ball: GPU memory full with %d frames per batch; using %d", len(inputs), half)
            return np.concatenate([self._infer(inputs[:half]), self._infer(inputs[half:])])

    def detect_chunk(
        self, video_path: Path, fps: float, segment_ids: np.ndarray, start: int, end: int,
        previous: pd.DataFrame | None, reader: FrameReader | None = None,
    ) -> pd.DataFrame:
        """Ball positions for frames [start, end). `reader` keeps the video open between chunks.

        Speed fix 3 (2026-12-01): the model runs on batches of frames, but the ball position is
        still picked frame by frame in order, because each pick depends on the previous one
        (TennisProject's outlier check). The result is the same as one frame at a time.
        """
        n = end - start
        xs = np.full(n, np.nan)
        ys = np.full(n, np.nan)
        conf = np.full(n, np.nan)

        # The outlier check compares with the last detection, also across a chunk boundary.
        last = previous.iloc[-1] if previous is not None and len(previous) else None
        carry = last is not None and bool(last["visible"]) and segment_ids[int(last["frame_idx"])] == segment_ids[start]
        prev_pred: list[float | None] = [None, None]
        sx = sy = 1.0
        window: deque = deque(maxlen=3)
        # Frames waiting for the model, in order: (frame_idx, model input, or None = no detection
        # possible because the 3-frame window would span a camera cut or the start of the video).
        pending: list[tuple[int, np.ndarray | None]] = []
        batch = self.batch_size()

        def flush() -> None:
            nonlocal prev_pred
            inputs = [inp for _, inp in pending if inp is not None]
            heatmaps = self._infer(inputs) if inputs else None
            j = 0
            for idx, inp in pending:
                if inp is None:
                    prev_pred = [None, None]
                    continue
                heatmap = heatmaps[j: j + 1]
                j += 1
                x, y = self.detector.postprocess(heatmap.copy(), prev_pred, scale=1, max_dist=MAX_JUMP_MODEL_PX)
                prev_pred = [x, y]
                if x is not None:
                    i = idx - start
                    xs[i], ys[i] = x * sx, y * sy
                    conf[i] = _peak_confidence(heatmap[0], x, y)
            pending.clear()

        for idx, frame in read_frames(video_path, max(0, start - 2), end, reader):
            if not window:
                sx = frame.shape[1] / MODEL_WIDTH
                sy = frame.shape[0] / MODEL_HEIGHT
                if carry:
                    prev_pred = [float(last["x"]) / sx, float(last["y"]) / sy]
            window.append(cv2.resize(frame, (MODEL_WIDTH, MODEL_HEIGHT)))
            if idx < start:
                continue
            same_shot = idx >= 2 and segment_ids[idx - 2] == segment_ids[idx]
            usable = same_shot and len(window) == 3
            pending.append((idx, self._model_input(window) if usable else None))
            if sum(inp is not None for _, inp in pending) >= batch:
                flush()
        flush()

        frame_idx = np.arange(start, end, dtype=np.int32)
        visible = ~np.isnan(xs)
        return pd.DataFrame(
            {
                "frame_idx": frame_idx,
                "t_ms": frame_times_ms(frame_idx, fps),
                "x": xs,
                "y": ys,
                "visible": visible,
                "interpolated": np.zeros(n, dtype=bool),
                "confidence": conf,
                "vx": np.nan,
                "vy": np.nan,
                "speed": np.nan,
                "is_bounce": np.zeros(n, dtype=bool),
                "bounce_prob": np.nan,
            }
        )


def _peak_confidence(heatmap: np.ndarray, x: float, y: float, radius: int = 2) -> float:
    """Highest heatmap value (0..255) near the detection, scaled to 0..1."""
    cx, cy = int(round(x)), int(round(y))
    patch = heatmap[max(0, cy - radius): cy + radius + 1, max(0, cx - radius): cx + radius + 1]
    return float(patch.max()) / 255.0 if patch.size else float("nan")


# ---------------------------------------------------------------- post-processing (whole track)


def interpolate_gaps(df: pd.DataFrame, segment_ids: np.ndarray, max_gap: int = MAX_INTERP_GAP) -> pd.DataFrame:
    """Linearly fill runs of up to `max_gap` missing frames that have a detection on both sides in the same shot."""
    df = df.copy()
    x = df["x"].to_numpy(dtype=float)
    y = df["y"].to_numpy(dtype=float)
    seg = segment_ids[df["frame_idx"].to_numpy()]
    interp = df["interpolated"].to_numpy(dtype=bool).copy()
    known = np.flatnonzero(~np.isnan(x))
    for a, b in zip(known[:-1], known[1:], strict=True):
        gap = b - a - 1
        if 0 < gap <= max_gap and seg[a] == seg[b]:
            w = np.arange(1, gap + 1) / (gap + 1)
            x[a + 1: b] = x[a] + (x[b] - x[a]) * w
            y[a + 1: b] = y[a] + (y[b] - y[a]) * w
            interp[a + 1: b] = True
    df["x"], df["y"], df["interpolated"] = x, y, interp
    return df


def compute_velocity(df: pd.DataFrame, segment_ids: np.ndarray) -> pd.DataFrame:
    """Velocity in pixels per second: central difference, or one-sided at the ends of a run."""
    df = df.copy()
    x = df["x"].to_numpy(dtype=float)
    y = df["y"].to_numpy(dtype=float)
    t = df["t_ms"].to_numpy(dtype=float) / 1000.0
    seg = segment_ids[df["frame_idx"].to_numpy()]
    n = len(df)
    vx = np.full(n, np.nan)
    vy = np.full(n, np.nan)
    for i in range(n):
        if np.isnan(x[i]):
            continue
        lo = i - 1 if i > 0 and not np.isnan(x[i - 1]) and seg[i - 1] == seg[i] else i
        hi = i + 1 if i < n - 1 and not np.isnan(x[i + 1]) and seg[i + 1] == seg[i] else i
        if hi == lo or t[hi] == t[lo]:
            continue
        vx[i] = (x[hi] - x[lo]) / (t[hi] - t[lo])
        vy[i] = (y[hi] - y[lo]) / (t[hi] - t[lo])
    df["vx"], df["vy"] = vx, vy
    df["speed"] = np.hypot(vx, vy)
    return df


class BounceModel:
    """TennisProject's CatBoost bounce detector, also exposing the raw score per frame."""

    def __init__(self, weights: Path):
        if not weights.exists():
            raise FileNotFoundError(f"Bounce model not found: {weights}")
        use_tennis_project()
        from bounce_detector import BounceDetector

        self.detector = BounceDetector(str(weights))

    def predict(self, x: list, y: list) -> tuple[dict[int, float], set[int], dict[int, tuple[float, float]]]:
        """Return (score per frame, bounce frames, smoothed positions) for one camera segment.

        Frame numbers are positions in the given lists. Mirrors BounceDetector.predict.
        """
        xs, ys = self.detector.smooth_predictions(list(x), list(y))
        features, frames = self.detector.prepare_features(xs, ys)
        if len(frames) == 0:
            return {}, set(), {}
        preds = self.detector.model.predict(features)
        scores = {f: float(p) for f, p in zip(frames, preds, strict=True)}
        ind = np.where(preds > self.detector.threshold)[0]
        bounces = set()
        if len(ind):
            bounces = {frames[i] for i in self.detector.postprocess(ind, preds)}
        positions = {f: (xs[f], ys[f]) for f in bounces}
        return scores, bounces, positions


def add_bounces(df: pd.DataFrame, segment_ids: np.ndarray, model: BounceModel) -> pd.DataFrame:
    """Run the bounce model per camera segment on the detected (not interpolated) positions."""
    df = df.copy()
    prob = np.full(len(df), np.nan)
    is_bounce = np.zeros(len(df), dtype=bool)
    x = df["x"].to_numpy(dtype=float).copy()
    y = df["y"].to_numpy(dtype=float).copy()
    interp = df["interpolated"].to_numpy(dtype=bool).copy()
    detected = df["visible"].to_numpy(dtype=bool)
    seg = segment_ids[df["frame_idx"].to_numpy()]
    for s in np.unique(seg):
        rows = np.flatnonzero(seg == s)
        xs = [float(x[r]) if detected[r] else None for r in rows]
        ys = [float(y[r]) if detected[r] else None for r in rows]
        scores, bounces, positions = model.predict(xs, ys)
        for f, p in scores.items():
            prob[rows[f]] = min(max(p, 0.0), 1.0)
        for f in bounces:
            r = rows[f]
            is_bounce[r] = True
            if np.isnan(x[r]):  # the bounce model extrapolated over a missed detection
                x[r], y[r] = positions[f]
                interp[r] = True
    df["x"], df["y"], df["interpolated"] = x, y, interp
    df["is_bounce"], df["bounce_prob"] = is_bounce, prob
    return df


# [CHANGE jump-filter 2026-10-17] NEW FUNCTION
def remove_jumps(df: pd.DataFrame, segment_ids: np.ndarray, frame_height: int = 720) -> pd.DataFrame:
    """Drop short runs of detections that jump away from the ball's path (another object picked up).

    Detections at most JUMP_PIECE_GAP frames apart that moved less than JUMP_LINK_PX_720P per frame
    (scaled to the frame height) form a piece of path. Walking through the pieces, the end of the last
    accepted piece is the trusted ball position. A short piece (at most JUMP_MAX_RUN detections) that
    does not continue from it is dropped when a later piece, starting within JUMP_MAX_JUDGE_GAP frames
    of the trusted position, does continue from it - the real ball carried on elsewhere. Otherwise the
    piece is accepted (e.g. the ball reappears after a long gap). Bounces and hits keep the ball within
    the per-frame limit, so real detections stay. Dropped frames get visible=False and no position.
    """
    df = df.copy()
    x = df["x"].to_numpy(dtype=float).copy()
    y = df["y"].to_numpy(dtype=float).copy()
    vis = df["visible"].to_numpy(dtype=bool).copy()
    conf = df["confidence"].to_numpy(dtype=float).copy()
    seg = segment_ids[df["frame_idx"].to_numpy()]
    link = JUMP_LINK_PX_720P * frame_height / 720.0

    def linked(i: int, j: int) -> bool:
        return seg[i] == seg[j] and np.hypot(x[i] - x[j], y[i] - y[j]) <= link * abs(j - i)

    pieces: list[list[int]] = []
    for i in np.flatnonzero(vis & ~np.isnan(x)):
        if pieces and i - pieces[-1][-1] <= JUMP_PIECE_GAP and linked(pieces[-1][-1], i):
            pieces[-1].append(i)
        else:
            pieces.append([i])

    drop: list[int] = []
    trusted: int | None = None
    for k, piece in enumerate(pieces):
        start = piece[0]
        judge = (trusted is not None and seg[start] == seg[trusted] and start - trusted <= JUMP_MAX_JUDGE_GAP
                 and len(piece) <= JUMP_MAX_RUN and not linked(trusted, start))
        if judge:
            later = next((q for q in pieces[k + 1:] if q[0] - trusted <= JUMP_MAX_JUDGE_GAP
                          and linked(trusted, q[0])), None)
            if later is not None:
                drop.extend(piece)
                continue
        trusted = piece[-1]
    if drop:
        x[drop], y[drop], conf[drop], vis[drop] = np.nan, np.nan, np.nan, False
    df["x"], df["y"], df["confidence"], df["visible"] = x, y, conf, vis
    return df


# [CHANGE jump-filter 2026-10-17] previous version, kept for reference:
# def finalize_ball_track(df: pd.DataFrame, segment_ids: np.ndarray, bounce_model: BounceModel | None) -> pd.DataFrame:
#     df = interpolate_gaps(df, segment_ids)
#     if bounce_model is not None:
#         df = add_bounces(df, segment_ids, bounce_model)
#     return compute_velocity(df, segment_ids)
def finalize_ball_track(
    df: pd.DataFrame, segment_ids: np.ndarray, bounce_model: BounceModel | None, frame_height: int = 720
) -> pd.DataFrame:
    df = remove_jumps(df, segment_ids, frame_height)  # [CHANGE jump-filter 2026-10-17] added line
    df = interpolate_gaps(df, segment_ids)
    if bounce_model is not None:
        df = add_bounces(df, segment_ids, bounce_model)
    return compute_velocity(df, segment_ids)
