"""Draw a match's Parquet tracks over its video, to check Modules 1-4 by eye.

Everything drawn comes from the stored tracks (not from the models), so this
shows exactly what later modules will read:
  green dot + trail   ball (hollow = interpolated)
  numbered ring       every detected bounce, "B<n>"; yellow = inside the singles court, red = outside
  red dots            the 14 court keypoints, blue line = net (only on valid court frames)
  boxes               player 1 (orange) / player 2 (cyan), with court position in metres
  minimap             top-right, court in metres (plus run-off) with players and numbered bounces;
                      a bounce in a shot without a court is counted but cannot be placed on it

Usage (from the repository root):
    .venv\\Scripts\\python scripts\\render_tracks.py --match-id 1
Output: data/media/<match_id>/tracks_overlay.mp4, converted to H.264 so browsers can play it
(app/video_encode.py; refinement 6). --no-h264 keeps OpenCV's mp4v file as before. The web app
starts this script itself (app/overlay.py) with --data-dir.
"""

import argparse
import os
import sys
from pathlib import Path

import cv2
import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.config import get_settings  # noqa: E402
from app.contracts.court import (  # noqa: E402
    DOUBLES_POLYGON_M,
    HALF_LENGTH_M,
    NUM_KEYPOINTS,
    SERVICE_LINE_Y_M,
    SINGLES_HALF_WIDTH_M,
    SINGLES_POLYGON_M,
)
from app.contracts.manifest import load_manifest  # noqa: E402
from app.contracts.tracks import read_track  # noqa: E402
from app.pipeline.video import iter_frames  # noqa: E402
from app.storage import manifest_path, match_dir, track_path  # noqa: E402
from app.video_encode import replace_when_free, to_browser_mp4  # noqa: E402

GREEN, YELLOW, RED, BLUE = (0, 255, 0), (0, 255, 255), (0, 0, 255), (255, 0, 0)
PLAYER_COLOURS = {1: (0, 140, 255), 2: (255, 255, 0)}
TRAIL = 7
MAP_SCALE = 14  # minimap pixels per metre
MAP_SIDE_M = 3.5  # run-off shown beside the doubles sidelines
MAP_BACK_M = 8.5  # run-off shown behind each baseline (players often stand 5-7 m back)
MAP_MAX_HEIGHT_FRAC = 0.85  # the minimap is scaled down to fit in this share of the frame height
ORANGE_RED = (0, 60, 255)


def minimap_size() -> tuple[int, int]:
    return int(2 * (5.485 + MAP_SIDE_M) * MAP_SCALE), int(2 * (HALF_LENGTH_M + MAP_BACK_M) * MAP_SCALE)


def minimap_point(x_m: float, y_m: float) -> tuple[int, int]:
    """Court metres -> minimap pixels (far baseline at the top), clamped to the minimap edge."""
    w, h = minimap_size()
    px = int((x_m + 5.485 + MAP_SIDE_M) * MAP_SCALE)
    py = int((HALF_LENGTH_M + MAP_BACK_M - y_m) * MAP_SCALE)
    return min(max(px, 4), w - 5), min(max(py, 4), h - 5)


def in_singles(x_m: float, y_m: float) -> bool:
    return abs(x_m) <= SINGLES_HALF_WIDTH_M and abs(y_m) <= HALF_LENGTH_M


def draw_minimap_court() -> np.ndarray:
    w, h = minimap_size()
    img = np.full((h, w, 3), (60, 110, 60), dtype=np.uint8)
    for poly in (DOUBLES_POLYGON_M, SINGLES_POLYGON_M):
        pts = np.array([minimap_point(x, y) for x, y in poly], dtype=np.int32)
        cv2.polylines(img, [pts], True, (255, 255, 255), 1)
    for y in (SERVICE_LINE_Y_M, -SERVICE_LINE_Y_M):
        cv2.line(img, minimap_point(-SINGLES_HALF_WIDTH_M, y), minimap_point(SINGLES_HALF_WIDTH_M, y), (255, 255, 255))
    cv2.line(img, minimap_point(0, SERVICE_LINE_Y_M), minimap_point(0, -SERVICE_LINE_Y_M), (255, 255, 255))
    cv2.line(img, minimap_point(-6.4, 0), minimap_point(6.4, 0), (200, 200, 200), 2)
    return img


def ball_court_position(court_row, x: float, y: float) -> tuple[float, float] | None:
    if court_row is None or not court_row["valid"]:
        return None
    h = np.array([[court_row[f"h{r}{c}"] for c in range(3)] for r in range(3)])
    p = cv2.perspectiveTransform(np.array([[[x, y]]], dtype=np.float64), h)[0, 0]
    return float(p[0]), float(p[1])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--match-id", type=int, required=True)
    parser.add_argument("--out", type=Path, help="output video (default data/media/<id>/tracks_overlay.mp4)")
    parser.add_argument("--data-dir", type=Path, help="data folder (default DATA_DIR from .env)")
    parser.add_argument("--no-h264", action="store_true", help="keep OpenCV's mp4v file (browsers cannot play it)")
    args = parser.parse_args()

    settings = get_settings()
    data_dir, match_id = (args.data_dir or settings.data_dir), args.match_id
    manifest = load_manifest(manifest_path(data_dir, match_id))

    def load(track):
        path = track_path(data_dir, match_id, track)
        return read_track(path, track) if path.exists() else None

    ball, court, players = load("ball"), load("court"), load("players")
    ball_by = ball.set_index("frame_idx") if ball is not None else None
    court_by = court.set_index("frame_idx") if court is not None else None
    players_by = players.groupby("frame_idx") if players is not None else None
    player_frames = set(players["frame_idx"]) if players is not None else set()

    out = args.out or match_dir(data_dir, "media", match_id, create=True) / "tracks_overlay.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    # OpenCV writes mp4v to a side file; it becomes `out` only when complete (converted to H.264).
    # The process id in its name keeps two renders of the same match from writing into one file.
    raw = out.with_name(f"{out.stem}.mp4v-{os.getpid()}.mp4")
    v = manifest.video
    writer = cv2.VideoWriter(str(raw), cv2.VideoWriter_fourcc(*"mp4v"), v.fps, (v.width, v.height))
    court_map = draw_minimap_court()
    map_h = court_map.shape[0]
    map_scale = min(1.0, MAP_MAX_HEIGHT_FRAC * v.height / map_h)

    # Every detected bounce gets a number in time order, also those in shots without a court.
    bounces = []  # (number, frame, pixel x, pixel y, court position or None)
    if ball is not None:
        for n, f in enumerate(ball.loc[ball["is_bounce"], "frame_idx"], start=1):
            bb = ball_by.loc[f]
            pos = None if np.isnan(bb["x"]) else ball_court_position(
                court_by.loc[f] if court_by is not None and f in court_by.index else None, bb["x"], bb["y"])
            bounces.append((n, int(f), bb["x"], bb["y"], pos))
    print(f"{len(bounces)} bounces:")
    for n, f, _, _, pos in bounces:
        where = "no court in this shot" if pos is None else (
            f"({pos[0]:.1f}, {pos[1]:.1f}) m, {'in' if in_singles(*pos) else 'OUT'}")
        print(f"  B{n}: frame {f}, {where}")

    for idx, frame in iter_frames(data_dir / v.path, 0, v.frame_count):
        court_row = court_by.loc[idx] if court_by is not None and idx in court_by.index else None
        minimap = court_map.copy()

        if court_row is not None and court_row["valid"]:
            for k in range(NUM_KEYPOINTS):
                cv2.circle(frame, (int(court_row[f"kp{k:02d}_x"]), int(court_row[f"kp{k:02d}_y"])), 4, RED, -1)
            cv2.line(frame, (int(court_row["net_x1"]), int(court_row["net_y1"])),
                     (int(court_row["net_x2"]), int(court_row["net_y2"])), BLUE, 2)

        if ball_by is not None:
            for j in range(TRAIL, -1, -1):
                if idx - j < 0:
                    continue
                b = ball_by.loc[idx - j]
                if np.isnan(b["x"]):
                    continue
                centre = (int(b["x"]), int(b["y"]))
                cv2.circle(frame, centre, 5 if j == 0 else 3, GREEN, 1 if b["interpolated"] else -1)
            b = ball_by.loc[idx]
            if not np.isnan(b["x"]):
                cv2.putText(frame, f"{b['speed']:.0f} px/s" if not np.isnan(b["speed"]) else "", (int(b["x"]) + 8,
                            int(b["y"]) - 8), cv2.FONT_HERSHEY_SIMPLEX, 0.5, GREEN, 1)
            # Bounces stay on the minimap for the rest of the video; the ring in the frame shows for 1 s.
            for n, f, bx, by, pos in bounces:
                if f > idx:
                    break
                colour = YELLOW if pos is None or in_singles(*pos) else ORANGE_RED
                if idx - f < round(v.fps) and not np.isnan(bx):
                    cv2.circle(frame, (int(bx), int(by)), 14, colour, 2)
                    cv2.putText(frame, f"B{n}", (int(bx) + 16, int(by) + 5), cv2.FONT_HERSHEY_SIMPLEX, 0.6, colour, 2)
                if pos is not None:
                    pt = minimap_point(*pos)
                    cv2.circle(minimap, pt, 5, colour, -1)
                    cv2.putText(minimap, str(n), (pt[0] + 6, pt[1] + 4), cv2.FONT_HERSHEY_SIMPLEX, 0.4, colour, 1)
            done = sum(1 for _, f, *_ in bounces if f <= idx)
            cv2.putText(frame, f"bounces: {done}/{len(bounces)}", (20, 60), cv2.FONT_HERSHEY_SIMPLEX, 0.7, YELLOW, 2)

        if idx in player_frames:
            for p in players_by.get_group(idx).itertuples(index=False):
                colour = PLAYER_COLOURS[int(p.player_id)]
                cv2.rectangle(frame, (int(p.x1), int(p.y1)), (int(p.x2), int(p.y2)), colour, 2)
                label = f"P{p.player_id} ({p.court_x:.1f}, {p.court_y:.1f}) m"
                cv2.putText(frame, label, (int(p.x1), int(p.y1) - 6), cv2.FONT_HERSHEY_SIMPLEX, 0.5, colour, 1)
                cv2.circle(minimap, minimap_point(p.court_x, p.court_y), 6, colour, -1)

        if map_scale < 1.0:
            minimap = cv2.resize(minimap, None, fx=map_scale, fy=map_scale, interpolation=cv2.INTER_AREA)
        mh, mw = minimap.shape[:2]
        frame[20:20 + mh, v.width - 20 - mw:v.width - 20] = minimap
        cv2.putText(frame, f"frame {idx}", (20, 30), cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        writer.write(frame)

    writer.release()
    if args.no_h264:
        replace_when_free(raw, out)
    else:
        print("converting to H.264 for the browser ...")
        to_browser_mp4(raw, out)
        raw.unlink(missing_ok=True)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
