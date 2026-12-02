# Tennex data contracts (v1)

These are the data formats that modules pass to each other. Every module must
read and write data **only** in these formats.

- **Source of truth:** the Python definitions in `backend/app/contracts/`.
- **Machine-readable copy:** `contracts/json/` (generated, do not edit by hand).
  Regenerate with `.venv\Scripts\python scripts\export_contracts.py`.
  A test fails if the copy is out of date.
- **Changing a contract** needs agreement first. Bump `schema_version`, update this file,
  regenerate the JSON, and fix every module that uses it.

## 1. Conventions

| Item | Rule |
|---|---|
| Frame index | `frame_idx`, 0-based index of the decoded frame in the source video |
| Time | `t_ms`, milliseconds from the start of the video (integer) |
| Pixel coordinates | origin top-left of the frame, x right, y down |
| Court coordinates | metres; origin = centre of the net on the ground; x positive to the **right** as seen from the camera; y positive **away** from the camera. Near baseline y = −11.885, far baseline y = +11.885 |
| Court half | `"near"` (y < 0, camera side) or `"far"` |
| Player ids | `1` = player on the near half when the match starts, `2` = the other. Ids follow the person after they change ends |
| Pairs | Pairs of values are always ordered (player 1, player 2) |
| Missing values | `null` in files/JSON, `NaN` in pandas. Never use sentinels like −1 |
| Timestamps (wall clock) | ISO 8601, UTC |

Court dimensions (ITF): singles half-width 4.115, doubles half-width 5.485,
service line 6.40 from the net, net height 0.914 m centre / 1.07 m posts.
In/out decisions use the **singles** polygon. See `backend/app/contracts/court.py`.

### The 14 court keypoints (TennisCourtDetector order)

| # | Name | court_x | court_y |
|---|---|---|---|
| 0 | far baseline, left doubles corner | −5.485 | 11.885 |
| 1 | far baseline, right doubles corner | 5.485 | 11.885 |
| 2 | near baseline, left doubles corner | −5.485 | −11.885 |
| 3 | near baseline, right doubles corner | 5.485 | −11.885 |
| 4 | far baseline, left singles | −4.115 | 11.885 |
| 5 | near baseline, left singles | −4.115 | −11.885 |
| 6 | far baseline, right singles | 4.115 | 11.885 |
| 7 | near baseline, right singles | 4.115 | −11.885 |
| 8 | far service line, left | −4.115 | 6.40 |
| 9 | far service line, right | 4.115 | 6.40 |
| 10 | near service line, left | −4.115 | −6.40 |
| 11 | near service line, right | 4.115 | −6.40 |
| 12 | far centre service line (T) | 0 | 6.40 |
| 13 | near centre service line (T) | 0 | −6.40 |

This order matches TennisProject's `CourtReference.key_points` (checked by `backend/tests/test_pipeline_vision.py`).

## 2. Storage layout

```
data/raw/<match_id>/                 original video
data/tracks/<match_id>/frames.parquet
data/tracks/<match_id>/ball.parquet
data/tracks/<match_id>/court.parquet
data/tracks/<match_id>/players.parquet
data/tracks/<match_id>/manifest.json
data/tracks/<match_id>/chunks/<track>/<chunk:05d>.parquet   checkpoints while processing
data/tracks/<match_id>/ball_model.parquet       the bounce model's own ball track (before the bounce rules)
data/tracks/<match_id>/bounce_report.json       racket hits and every bounce the rules removed or added
data/tracks/<match_id>/events.jsonl             Module 6: accepted events, one Event per line
data/tracks/<match_id>/gate_rejections.jsonl    Module 6: candidates refused by the gatekeeper (GateRejection)
data/tracks/<match_id>/game_states.jsonl        Module 5: the GameState after every score change
data/media/<match_id>/               audio, highlights, report PDF
```

Use the helpers in `backend/app/storage.py`; never build these paths by hand.

## 3. Per-frame tracks (Parquet)

Always write and read these files with `write_track()` / `read_track()` from
`app.contracts.tracks`. Both validate the file:

- the columns must match exactly (none missing, none extra);
- non-nullable columns must not contain nulls;
- rows must be sorted by `frame_idx`, with no duplicate row keys;
- `frame_idx` and `t_ms` must be at least 0.

All files start with `frame_idx` (int32) and `t_ms` (int64).

**Track version 2** (Phase 5, 2026-12-02) added `frames.is_play` and `court.held`. Each file
stores its version in the Parquet metadata. Version 1 files still load: `read_track()` adds
`is_play = true` (not classified, so every frame counts as play, as before) and `held = false`.

### frames.parquet (Module 1), one row per frame

| column | type | null | meaning |
|---|---|---|---|
| segment_id | int32 | no | +1 after every camera cut |
| is_cut | bool | no | first frame after a cut |
| is_play | bool | no | the frame's camera shot shows play (not a replay, close-up or crowd shot); true until the `play` step has classified it |

A camera shot is play when it lasts at least 1 s, a detected (not held) valid court is found in
at least 80% of its frames and both players in at least 70% (`backend/app/pipeline/play.py`).
The event engine ignores hits and bounces in frames where `is_play` is false (TS-10).

### ball.parquet (Module 2), one row per frame

| column | type | null | meaning |
|---|---|---|---|
| x, y | float32 | yes | ball centre, pixels |
| visible | bool | no | detected by the model in this frame |
| interpolated | bool | no | x/y were filled in, not detected |
| confidence | float32 | yes | detector score 0–1 |
| vx, vy, speed | float32 | yes | pixels per **second** |
| is_bounce | bool | no | ground contact frame |
| bounce_prob | float32 | yes | CatBoost probability |

### court.parquet (Module 3), one row per frame

| column | type | null | meaning |
|---|---|---|---|
| valid | bool | no | keypoints and homography usable |
| held | bool | no | no usable court in this frame; the row copies the last valid one of the same camera shot, at most 2 s earlier (FR17.10) |
| kp00_x … kp13_y | float32 | yes | the 14 keypoints, pixels |
| h00 … h22 | float64 | yes | homography H, row-major, pixel → court metres |
| reproj_error_px | float32 | yes | mean keypoint reprojection error |
| net_x1, net_y1, net_x2, net_y2 | float32 | yes | net line in pixels, left post → right post |

The boundary polygons in metres are constant (`SINGLES_POLYGON_M`, `DOUBLES_POLYGON_M`).
Module 3 builds its per-frame court geometry object from this row plus those constants.

### players.parquet (Module 4), one row per frame and player

| column | type | null | meaning |
|---|---|---|---|
| player_id | int8 | no | 1 or 2 |
| track_id | int32 | yes | raw tracker id |
| x1, y1, x2, y2 | float32 | no | bounding box, pixels |
| cx, cy | float32 | no | bounding box centre, pixels |
| court_x, court_y | float32 | yes | feet position (bottom-centre of box), metres |
| court_half | string | yes | "near" / "far" |
| confidence | float32 | yes | detector score |

The row key is (`frame_idx`, `player_id`).

## 4. JSON contracts

| Contract | Python | Produced by | Used by |
|---|---|---|---|
| Event | `events.Event` | M6 (and manual corrections) | M5, M7, M11, M12, M13, M14, web |
| GateRejection | `events.GateRejection` | M6 gatekeeper | audit view, threshold tuning |
| GameState | `game_state.GameState` | M5 | M6, M7, M14, web |
| WsMessage | `messages.WsMessage` | backend | web (WebSocket) |
| RunManifest | `manifest.RunManifest` | M1–M4, Colab notebooks | backend loader |

**Event types:** `ace`, `fault`, `double_fault`, `net_fault`, `let`, `winner`,
`unforced_error`, `in_out_call`.

Events must follow these rules (the model enforces them):

- `point_winner` is set exactly when `ends_point` is true.
- `ace`, `double_fault`, `winner` and `unforced_error` always end the point.
- `fault` and `let` never end the point.
- `in_out_call` needs `call` set to `"in"` or `"out"`.
- Corrections never edit an event. A new `manual` event with `supersedes = <old event_id>` replaces it.

**GameState:**

- All pairs are (player 1, player 2).
- `points` holds raw counts and `point_display` holds the text shown ("0", "15", "30", "40", "AD", or the tiebreak numbers).
- `phase` is one of `not_started`, `in_progress`, `tiebreak`, `finished`.
- `winner` is set exactly when `phase` is `finished`.

**WsMessage:** `{schema_version, type, match_id, ts, payload}`. The type is one of
`status`, `progress`, `event`, `score`, `commentary` or `error`.
`backend/app/contracts/messages.py` lists the payload for each type.

**RunManifest (schema_version 3):**

- Records the video info and, for each stage, its status, model, device, chunk size and completed chunks.
- Stages, in processing order: `frames`, `ball`, `court`, `players` (chunked, one Parquet track each),
  then `play`, `bounce_rules` and `events` (one step each; `total_chunks` is 0 and `output` names
  the file they wrote: `frames.parquet`, `bounce_report.json`, `events.jsonl`). Version 2 added
  `bounce_rules` and `events`; version 3 added `play`.
- A one-step stage is redone when a stage it reads finished after it started (for example the
  ball stage was re-run): see `stage_is_fresh` in `backend/app/pipeline/stages.py`.
- Older manifests still load and are saved as version 3.
- It is written atomically.
- A restarted run continues from `next_chunk()`.

## 5. Draft contracts (fixed in their own module plan)

These are not final yet. They will be agreed in the module that produces them:

- **Shot** (M12): event_id, player_id, shot_type (serve/forehand/backhand/volley), frame_idx, court position, confidence, classifier.
- **Commentary** (M7): event_id, t_ms, text, generator (claude/groq/template), latency_ms, grounding_passed, audio_path (M8).
- **Win probability point** (M14): point index, after_event_id, p_player1, p_serve/return estimates, set boundary flag.
