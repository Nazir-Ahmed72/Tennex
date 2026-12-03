# Tennex progress

Single place that records what is built, what remains and what was decided. Read this first in every
session and update it after every step (date, what changed, test result). Requirements live in
docs/Tennex_SRS.pdf and docs/Tennex_Scope.pdf; module numbers follow the scope (1-11).

Last full code review: 2026-11-30. Unit tests: 468 passed, 1 skipped (matplotlib not installed); frontend (Vitest): 20 passed.

## How the pipeline runs today

Through the web app: an upload queues a job and the API starts scripts/worker.py in .venv-vision,
which runs app/pipeline/orchestrator.run_match (frames -> ball -> court -> players -> play ->
bounce rules -> events), writes progress to the jobs table and loads events and game states into the database.
One job at a time, oldest first; the WebSocket /ws/matches/{id} streams the status. Vision needs
.venv-vision (numpy 1.26, opencv 4.11, torch, plus SQLAlchemy/psycopg for the worker) and the
TennisProject clone in third_party/; the web backend uses .venv (numpy 2, opencv 5).

The CLI steps still work for development:

    .venv-vision\Scripts\python scripts\worker.py --match-id N        (whole pipeline for a DB match)
    .venv-vision\Scripts\python scripts\run_vision.py --match-id N --video data\clips\x.mp4
    .venv-vision\Scripts\python scripts\run_events.py --match-id N
    .venv\Scripts\python scripts\render_tracks.py --match-id N
    .venv\Scripts\python scripts\import_tracks.py --match-id N --from <Colab data/tracks/<id> folder>

Results are files: data/raw/<id>/ (video copy), data/tracks/<id>/ (frames/ball/court/players
.parquet, manifest.json, chunks/, ball_model.parquet, bounce_report.json, events.jsonl,
gate_rejections.jsonl, game_states.jsonl), data/media/<id>/tracks_overlay.mp4. Frames are never
stored as images; the video is decoded on the fly. CPU speed: about 2 h for a 30 s 720p clip, so
heavy runs go to Colab T4 (notebooks/).

## Module status

| Module | Status | Notes |
|---|---|---|
| 1 Ingestion | Mostly done | Local file copy, exact frame count, PySceneDetect cuts -> frames.parquet; play / non-play per camera shot (Phase 5, play.py). Missing: yt-dlp intake. |
| 2 Ball + bounce | Done | TrackNet + CatBoost (TennisProject weights), jump filter, gap interpolation, velocity, bounce_rules.py (hits, R1-R5, undo). Detection rate 62-84%; accuracy vs labels not measured. |
| 3 Court | Done | 14 keypoints, pixel->metre homography, reprojection validity, net line. Detected on every 10th frame + each shot start, nearest detection reused in between (speed fix 2). FR17.10: last valid homography held up to 2 s within a shot (held column). |
| 4 Players | Done | YOLOv8s + ByteTrack, one player per half. player_id is fixed by half (TODO), not swapped at change of ends. |
| 5 Scoring FSM | Done | Full ITF rules, tiebreaks, serve rotation, change of ends, replay with manual corrections. |
| 6 Event engine | Implemented, low recall | Ace, fault, double fault, net fault, winner, unforced error, gatekeeper, in/out with uncertainty and close_call flag. Ignores hits and bounces outside play (TS-10, Phase 5). Missing: LET/net contact, in_out_call emission. Match 6 (90 s): 1 event. |
| 7 Commentary | Not started (deferred) | Only config keys (Anthropic and Groq). |
| 8 TTS | Not started (deferred) | Only config keys (Coqui, ElevenLabs). |
| 9 Web app | In progress | Phase 1 done: DB schema (migration 0002). Phase 2 done: FastAPI app factory, JWT auth (sign-up, sign-in with lockout, me, refresh), admin approvals, role and ownership checks, create_admin CLI. Phase 3 done: upload (streamed, MP4 <= 4 GB, OpenCV check, job queued), own/admin/public lists, delete, events, game states, video and overlay with Range. Phase 4 done: orchestrator run_match, worker + FIFO launcher with dead-worker detection, retry, Colab import, WebSocket status. Phase 4b done: PROCESSING_MODE local/colab, automatic Colab processing through Google Drive (docs/processing.md). Phase 5 done: play / non-play. First frontend (part of Phases 7 + 8, agreed with the user for the 30% demo): sign-in/up, pending, approvals, my matches, upload, live status, overlay video in the browser; no score/events view yet. Phase 6 (player identity) moved to the 60% milestone. Role screens (2026-12-03, SRS Table 2.2/UI-2): viewer public matches + public match view (overlay), My Matches search/filter/sort/queue position, Organizer Tournaments (M13), admin All Matches, Users & Approvals with account management (M14), Publish (M15). Not built: Evaluation tools (M16, needs EngineConfig: 60%). |
| 10 PDF report | Not started | |
| 11 Highlights | Not started | Includes auto-zoom close-call replay. |
| Evaluation TS-1..14 | Not started | No labels, no evaluate script. |

## Database

SQLAlchemy 2 + Alembic, PostgreSQL in .env (DATABASE_URL=postgresql+psycopg://...@localhost:5432/tennex,
driver psycopg[binary]); tests use their own temporary SQLite file. Enums are stored as strings.
Models in backend/app/db/models.py; contract <-> row conversion in backend/app/db/records.py.

| Migration | Tables |
|---|---|
| 0001 | `matches` (id, title, source_type, source_uri, video_path, status, progress, error_message, duration_s, fps, width, height, frame_count, created_at, updated_at) |
| 0002 | `users` (email and username unique, password_hash, full_name, organisation, role general/coach/broadcaster/organizer/admin, status pending/active/rejected/deactivated, failed_login_count, locked_until, created_at, approved_at, rejected_at, approved_by -> users); `tournaments` (organizer_id -> users, name, start/end date); `matches` + owner_id -> users (nullable only for pre-0002 rows), visibility private/public (default private), tournament_id (SET NULL), round, match_date, player1/2_name, surface hard/clay/grass, best_of 3/5 (check); `jobs` (match_id CASCADE, stage, status queued/running/done/failed, progress 0..1 check, error, pid, created/started/finished_at); `events` (event_id pk, match_id CASCADE, type, frame_idx, t_ms, player_id, ends_point, point_winner, source, supersedes, data JSON = other Event fields); `game_states` (match_id CASCADE, after_event_id, t_ms, state JSON = GameState); `settings` (key pk, value JSON, updated_at) |
| 0003 | `jobs.runner` local/colab (Phase 4b) |
| 0004 | `tournaments.venue` + unique (organizer_id, name) (FR13.2); `matches.published_at` (FR3.1, FR3.3; already public matches get updated_at) |

Fields beyond the original refinement-5 list, taken from the SRS (agreed 2026-11-30): username,
organisation (FR2.1), status deactivated (FR1.3, FR14.4, SEC-3), failed_login_count + locked_until
(SEC-5, FR22.4), rejected_at (FR14.3), matches.round + match_date (FR6.3, FR6.4).
Job queue decision (agreed 2026-11-30): one job runs at a time, global FIFO (FR17.1, FR6.6), not
one per match.

## Web API

Start from backend/: `..\.venv\Scripts\uvicorn app.main:create_app --factory --reload`. It migrates the
database on start and refuses to start without a JWT_SECRET of 32+ characters. Code: app/main.py,
app/api/ (deps, errors, schemas, routes/), app/security.py, app/accounts.py, scripts/create_admin.py.

| Endpoint | Who | Requirement |
|---|---|---|
| GET /api/health | anyone | 503 if the database is down |
| POST /api/auth/register | visitor | FR2, FR22.1: account Pending; roles general/coach/broadcaster/organizer only (FR2.2) |
| POST /api/auth/login | visitor | FR1.1-1.3, FR22.2-22.5: username or email; generic error; status shown only after a correct password; 5 failures lock 15 min (SEC-5) |
| GET /api/auth/me, POST /api/auth/refresh | signed in | token lasts 30 min; the client refreshes while active (SEC-6) |
| GET /api/admin/users?status=&role=&q= | admin | FR14.1, FR14.5; oldest first |
| POST /api/admin/users/{id}/approve, /reject | admin | FR14.2, FR14.3, FR22.6; Pending only, else 409 |
| POST /api/admin/users/{id}/role {role}, /deactivate, /reactivate, /reset_password {password, password_confirm} | admin | FR14.4, LI-15: not on the admin's own account; never leaves zero active admins (409); reset and reactivate clear the sign-in lockout |
| GET /api/admin/publishable?q=&state= | admin | FR15.2, FR15.5: administrators' uploads with publish_state processing/ready/published/failed |
| POST /api/admin/matches/{id}/publish, /unpublish | admin | FR15.3, FR15.4: admin uploads only (409), publish needs completed (409), sets published_at and starts the overlay render if missing |
| GET/POST /api/tournaments, GET /api/tournaments/{id}, /{id}/matches?q=&round=&status=, /other/matches | organizer | FR13.1-13.5, SEC-2: organizers only (403 for every other role, admins too); another organizer's tournament is 404; names unique per organizer (409, case-insensitive); matches by round (R32 ... Final, Other), then newest |
| POST /api/matches (multipart) | signed in | FR6.1-6.6, SEC-10: video (.mp4, <= 4 GB, must decode in OpenCV), player1/2_name (2-60, required), title (default "P1 vs P2"), surface, best_of 3/5, match_date (not future), tournament_id + round (organizer's own tournament, or admin) |
| GET /api/matches?q=&status=&order=&mine= | signed in | FR5.1-5.3, FR1.4, FR6.8: own matches, admin all (owner_username) unless mine=true; newest/oldest; every row has tournament_name and queue_position |
| GET /api/matches/public?q=&order= | anyone | FR3.1-3.3, FR22.9, FR22.10: visibility public only, by published_at; no owner or error fields |
| GET /api/matches/public/{id}, /public/{id}/overlay, /public/{id}/overlay/status | anyone | FR3.5, FR4.1, FR4.6: published matches only (others 404); overlay with Range; viewers never start a render |
| GET /api/matches/{id} | owner or admin | SEC-1, FR22.7; anyone else gets the same 404 as a missing match (FR22.8) |
| DELETE /api/matches/{id} | owner or admin | DB cascade + storage.delete_match_files; 409 while its job is running |
| GET /api/matches/{id}/events | owner or admin | Event contracts by t_ms; events replaced by a manual correction left out |
| GET /api/matches/{id}/game_states | owner or admin | [{t_ms, state: GameState}] by t_ms |
| GET /api/matches/{id}/video, /overlay | owner or admin | FileResponse with HTTP Range (206/416), path must stay inside DATA_DIR |
| POST /api/matches/{id}/retry | owner or admin | FR17.16: a failed match is queued again (finished stages are kept); 409 otherwise |
| WS /ws/matches/{id} | owner or admin | FR7.1, FR7.3: first client message {"token"}; then WsMessage status {status, progress, stage, message} on every change and error {message, stage} on failure; closes 1000 when completed/failed, 4401 no token, 4404 not allowed or missing |

Upload details: the file is copied 1 MB at a time to data/raw/<id>/video.mp4 (written as .part and
renamed after the OpenCV check; the original name is kept in source_uri). fps, size and an
estimated duration come from the header; the exact frame_count is set by Module 1 in the worker.
The match is created Registered, then set Queued with a queued job (app/jobs.py); nothing is
left behind when validation fails. If data/raw|tracks|media/<new id> already exists (CLI runs before the database was
used, e.g. ids 1-6 on the dev machine), those folders are moved to data/orphans/<area>_<id>_<time>
so old tracks are never resumed as if they belonged to the new upload.
Public viewing without sign-in covers the overlay video only (FR4.1, FR4.6); events, statistics,
highlights and commentary of public matches (FR4.2-FR4.5) come with the 60% milestone.

## Processing (worker and orchestrator, Phase 4)

- app/pipeline/orchestrator.run_match(settings, match_id, on_progress, video=, best_of=, force=)
  runs frames, ball, court, players, bounce_rules, events. Chunked stages skip when done; the two
  step stages (manifest v2, recorded by stages.record_step) rerun when an upstream stage finished
  after they started (stage_is_fresh). on_progress gets (stage, overall 0..1) from STAGE_WEIGHTS.
  A failure is raised as StageFailed(stage, cause).
- bounce_rules.refine_match no longer compares file modification times: the backup
  ball_model.parquet is current when the last BOUNCE_RULES run started after the BALL stage
  finished. undo_match removes the stage. Manifests from before v2 still use the old mtime record.
- app/jobs.py: start_worker_if_idle starts scripts/worker.py with VISION_PYTHON (default
  .venv-vision/Scripts/python.exe) for the oldest queued job when none is running, stores the pid,
  logs to logs/worker_<id>.log. Called on upload, on retry, at API start and by the worker when
  it finishes (so the queue moves without the API). A running job whose pid is gone is failed with
  a clear message (checked by the launcher and by the WebSocket poll), so a crash never blocks
  the queue. Two simultaneous uploads could in theory both launch; acceptable for one machine.
- app/worker.process_match: claims the job, ProgressWriter writes stage/progress to jobs and
  matches (at most once a second per stage), app/results.load_results replaces the match's events
  and game_states rows from the JSONL files (state t_ms = its event's t_ms, 0 at the start),
  exact video metadata from the manifest; failure -> job and match failed with "Processing
  stopped at the <stage> stage: <reason>" (FR17.16).
- app/importer.import_match (scripts/import_tracks.py, runs in .venv): validates every track with
  read_track, the manifest and both JSONL files; copies the folder into data/tracks/<id>/ (old
  folder to data/orphans/), renumbers manifest and results to the match, points the manifest at
  the uploaded video, warns when frame counts differ by more than 2 %, loads the DB and closes the
  queued job as "imported". The match must exist (upload first) and must not be running.

## Local or Colab processing (Phase 4b)

Full guide for users: docs/processing.md. PROCESSING_MODE=local|colab in .env picks the runner
for new jobs (restart the API to switch); jobs.runner records where each job started, so a switch
never disturbs a job under way. A runner that is not available leaves jobs queued, never falls
back to the other one.

- app/runners/local.py: start scripts/worker.py (Phase 4 code). app/runners/colab.py: mark the job
  running with stage colab_sending; the sync agent does all file work.
- Exchange folder (EXCHANGE_DIR = G:\My Drive\Tennex_gpu = /content/drive/MyDrive/Tennex_gpu):
  jobs/match_<id>/ with data/raw/<id>/video.mp4 + job.json (PC), claimed/progress/done.json
  (Colab), cancel (PC), data/tracks/<id>/ (Colab). One writer per file, atomic writes, sizes
  checked because Drive syncs in any order (app/exchange.py).
- app/sync_agent.py runs every 5 s inside the API whenever EXCHANGE_DIR is set (also in local
  mode): sends the video, mirrors progress into jobs/matches, imports results with
  importer.import_folder once every file in done.json has synced (fails after 2 h), deletes the
  job folder after import, keeps it after a failure so a retry resumes, tidies folders of
  deleted/moved matches (asks a busy Colab to stop first), starts the next queued job.
- app/colab_worker.py on Colab: oldest pending job, waits for the full video, claims it, runs
  run_match with DATA_DIR inside the job folder, progress every stage plus a 60 s heartbeat,
  done.json with every result file and size; a claim whose heartbeat is older than 5 min is
  taken over (dead session); `cancel` stops it at the next progress call.
- Colab never sees the database or the PC. One job at a time across both runners (FIFO).

Errors are `{"detail": {"code", "message"}}`. A wrong role gets 403 "You don't have permission to
view this page" (FR22.11); 422 validation errors name every invalid field (USE-3). The account is
re-read on every request, so deactivation takes effect at once. Not built yet (FR14.4): change
account type, deactivate/reactivate, admin password reset, admin creating further admins.

## Pipeline speed (2026-12-01)

Colab T4, match 101 (US Open, 12,207 frames at 50 fps) before the fixes: 61 min (ball 25, court 27,
players 8); every chunk was slower than the last. Fixes:

1. app/pipeline/video.py FrameReader: one open video per stage, read straight through. Before,
   every chunk decoded the video from frame 0 to its start (cost grows with the square of the
   length: ~79 extra hours per stage for a 2-hour match). Exact: same frames, byte for byte.
2. court.py COURT_STRIDE = 10: detect on key frames (every 10th, each shot start, each chunk
   start), reuse the nearest key frame of the same shot. Per-frame court work is mostly CPU
   (circle/line searches, homography search), so the GPU barely helped it.
3. (batch 8 frames per TrackNet call) tried and REMOVED: on Colab's T4 it was slower (139-142 vs
   123-127 ms per frame); one frame already keeps the GPU busy. Ball runs one frame per call, as
   in TennisProject.
4. (copy the video to Colab's local disk) not done: see below. Instead, fix 4 became ball.py
   BALL_HALF_PRECISION = True: TrackNet under torch.autocast float16 on CUDA only (CPU unchanged).
   Colab T4, 1,000 frames: 130 -> 58 ms/frame (2.25x); ball found on the same frames except 3 of
   1,000; positions within 1 px on 555/580 frames, 4 over 5 px (max 11.3 px). Full match (match 3
   vs match 2): ball 27.3 -> 11.1 min, same 13 events and score, so it is kept (see Log).

Pipeline time for this 4-minute video on a T4 now: about 18 min (frames 1, ball 11, court 3,
players 3), was 61. Ball is still ~60% of it.
   Copying the video to Colab's local disk was not done: the frames stage read the whole video
   from Drive in 44 s, so reading is not the bottleneck.

## Architecture refinements (agreed 2026-11-30)

1. API process (.venv, FastAPI) and worker process (.venv-vision) talk only through the DB and data/.
   jobs table; API starts scripts/worker.py with subprocess; worker reports progress to the DB.
   scripts/import_tracks.py imports results processed on Colab.
2. One orchestrator run_match(match_id); manifest stages extended with BOUNCE_RULES, EVENTS
   (later COMMENTARY, REPORT, HIGHLIGHTS).
3. Play/non-play: hold last valid homography up to 2 s (FR17.10) and add is_play to frames.parquet
   (track schema v2); event engine ignores non-play frames (TS-10). Done 2026-12-02 (Phase 5).
4. Player identity from the FSM: court_half is the fact in players.parquet; add near_player to
   GameState; per-player views join on game states (FR17.13). Moved to 60% (2026-12-03): it is
   scoring-side (Modules 5/6 and the GameState contract, no vision change) and only matters for
   the score and per-player views, which are built at 60%.
5. DB schema above; JWT auth (PyJWT + bcrypt), require_role dependency, ownership check on every
   match endpoint (SEC-1, SEC-2), first admin created by CLI.
6. Browser-playable video: FFmpeg H.264 + faststart after rendering; range-request video endpoint.
7. EngineConfig for thresholds, stored in settings table, saved in manifest (FR16.2).
8. Commentary generated offline per event and shown in sync with playback by t_ms; WebSocket only
   for processing status.
9. Evaluation harness: labels/<match_id>/ (Label Studio exports) + scripts/evaluate.py per TS-n.
10. Contracts cleanup: remove M12-M14 references, define Commentary contract, decide in_out_call.

Constraint: pretrained models only, no fine-tuning.

## Milestones

- 30% (SDS presentation): Modules 1-6 working end to end; refinements 1, 2, 3, 5, 6; FastAPI with
  signup, admin approval, login, upload, jobs + worker, match status page; React + Tailwind basic
  UI; PostgreSQL through Alembic; overlay video playable in browser. Decided 2026-12-03: the 30%
  UI shows the overlay only (no score/events view).
- 60%: refinement 4 (player identity, Phase 6: it feeds the score and per-player views);
  refinements 7-10; dashboard (score, event log, close calls, ball placement, coverage);
  public matches; tournaments; Module 7 commentary + Module 8 TTS; first labelled clip and TS-1/2/3.
- 100%: Module 10 PDF report, Module 11 highlights and close-call replay, full evaluation TS-1..14
  on 3 labelled matches, demo video, thesis.

## Log

- 2026-11-30: Full code review; PROGRESS.md created; architecture refinements agreed.
- 2026-11-30: Phase 1 (refinement 5, DB schema). Migration 0002 adds users, tournaments, jobs, events,
  game_states, settings and extends matches; SRS fields added (username, organisation, deactivated,
  lockout, round, match_date). app/db/records.py converts Event/GameState <-> rows. psycopg[binary]
  in requirements.txt. Applied to local PostgreSQL (upgrade, downgrade to 0001, upgrade again: OK).
  Tests: 150 passed, 1 skipped (16 new in test_db_schema.py; test_db checks every table against the
  migration head).
- 2026-12-01: Phase 2 (refinement 5; Module 9 FE-11, FE-12, FE-17; SEC-1..SEC-6). FastAPI factory
  with CORS, logging, migrate on start, /api/health. PyJWT + bcrypt auth: register, login with
  lockout, me, refresh. Dependencies get_current_user, require_role, get_owned_match. Admin user
  list/approve/reject. scripts/create_admin.py. JWT_SECRET/JWT_EXPIRE_MINUTES in config and
  .env.example; PyJWT and bcrypt in requirements.txt. Smoke-tested with uvicorn on local PostgreSQL.
  Tests: 239 passed, 1 skipped (89 new in test_api_auth, test_api_access, test_security,
  test_create_admin; one checks that the API never imports torch, ultralytics or catboost).
- 2026-12-01: Phase 3 (upload and matches API). POST/GET/DELETE /api/matches, /public, /events,
  /game_states, /video and /overlay with Range; app/media.py (OpenCV header + first-frame check),
  app/jobs.py (queue, Phase 4 hook), storage.raw_video_path/overlay_path/set_aside_leftovers.
  Smoke test: the 10 s 720p clip uploaded through uvicorn (scratch SQLite + scratch data dir),
  stored copy byte-identical, Range answered 206, .avi refused. Tests: 306 passed, 1 skipped
  (67 new in test_api_matches.py, including every match endpoint x every non-admin role refused).
- 2026-12-01: Phase 4 (refinements 1 and 2). StageName + BOUNCE_RULES, EVENTS (manifest v2, JSON
  regenerated, contracts/README updated); orchestrator.run_match; record_step/stage_is_fresh;
  refine_match/undo_match on the manifest stage (mtime only for pre-v2); run_events records its
  stage; result file names moved to storage.py; app/results.py, app/jobs.py (launcher, pid check),
  app/worker.py + scripts/worker.py, app/importer.py + scripts/import_tracks.py, POST .../retry,
  WS /ws/matches/{id}; VISION_PYTHON setting; SQLAlchemy + psycopg added to requirements-vision.txt
  and installed in .venv-vision. Tests: 361 passed, 1 skipped (55 new: test_orchestrator,
  test_bounce_manifest, test_worker, test_importer, test_api_status; the isolation test now also
  forbids app.worker and the orchestrator in the API process).
  End-to-end on CPU (scratch SQLite + data dir, real uvicorn and real worker): video1_10s_720p.mp4
  uploaded over HTTP, the API started the worker, 39 min in total (ball 21 min, court 17 min,
  players 1 min, bounce rules + events < 1 s); match completed with frame_count 300; 7 hits,
  bounces 7 -> 6; 1 event (first-serve fault, out by 1.77 m, t=2.03 s) and 2 game states served by
  /events and /game_states; the WebSocket sent the completed status and closed; worker exited.
- 2026-12-01: Phase 4b (Colab processing through Google Drive; agreed after the 40 min CPU run).
  PROCESSING_MODE (local|colab) + EXCHANGE_DIR settings; migration 0003 jobs.runner; app/runners/
  (local.py = the Phase 4 launcher moved unchanged, colab.py); app/jobs.py keeps only the queue;
  app/exchange.py (folder format), app/sync_agent.py (PC side, background thread in the API),
  app/colab_worker.py + scripts/colab_worker.py (Colab side), notebooks/colab_runner.ipynb;
  importer split into import_folder (shared) + import_match (CLI), chunks no longer copied;
  failure wording moved to app/pipeline/failures.py; POST .../process_locally; deleting a match on
  Colab allowed (Colab told to stop); status text says where a match runs; docs/processing.md
  (switching guide). Drive + Colab set up on the dev machine (My Drive/Tennex_gpu with the 4 model
  files). Tests: 386 passed, 1 skipped (25 new in test_colab_mode.py: full round trip with a temp
  folder as Drive and a fake pipeline, progress, waiting for sync and timeout, failure + retry
  resuming in the same folder, contract-breaking results, queue moving on, tidying, Colab claim /
  cancel / takeover / heartbeat, API actions, migration backfill). One existing test now patches
  popen_worker in app/runners/local.py instead of app/jobs.py (same code, moved).
- 2026-12-01: First real colab-mode run: video1_10s uploaded through the API, processed on Colab
  in 1.5 min (CPU: 39 min), imported automatically; same fault event as the CPU run.
- 2026-12-01: Pipeline speed fixes 1-3 (section "Pipeline speed"). Checked on the US Open video
  (match 101, Colab GPU results as reference): (1) all 12,207 frames read in 500-frame chunks with
  the ball stage's 2-frame overlap are byte-identical to a straight read, video opened once;
  (2) simulated on Colab's per-frame court, every 10th frame moves bounces 2.7 cm mean / 9 cm p95,
  and re-running bounce rules + events gives the same 91 bounces, the same 13 events and the same
  score (in/out margins within 5 cm); the real court code on frames 6000-6499 made 52 detections
  for 500 rows, same valid count (336) as Colab, keypoints 1.9 px from Colab's (CPU vs GPU
  included), ~9.5x faster on this CPU; (3) real TrackNet on frames 6000-6039: batched output
  identical to one frame at a time. Tests: 400 passed, 1 skipped (14 new: test_video_reader.py,
  test_speed_fixes.py). Still to measure: the new stage times on Colab.
- 2026-12-01: Speed fixes measured on Colab (match 2 = the US Open video through colab mode, compared
  with match 101 = old code). Pipeline 61 -> 33 min: court 26.5 -> 3.2 min, players 7.8 -> 2.9 min,
  ball 25.2 -> 27.3 min (now 134 ms/frame flat; the old first chunk was 91 ms/frame, so batching
  did not help and may hurt: to benchmark on Colab). Results: frames, ball_model, ball (7,818
  positions, 114 -> 91 bounces) and bounce_report identical; same 13 events and score; court
  valid 8,339 -> 8,340, keypoints 0.84 px mean; bounce positions 2.7 cm mean, max 36 cm (frame
  968, where the old per-frame court itself jumped); players 16,631 rows identical boxes, far
  player's court_y frame-to-frame jumps > 1 m down from 37 to 5 (the old per-frame court jittered
  at the far baseline). The dead-session takeover also worked (session restarted mid-job, the new
  one resumed after 5 min with frames already done). End to end 50 min incl. ~9 min Drive upload.
- 2026-12-01: Speed fix 3 removed (Colab benchmark, 300 frames: batch 1 = 123-127 ms/frame, batch 8 =
  139-142). ball.py is the pre-fix code plus only the FrameReader; the batch test replaced by one
  checking that ball chunks share one open video with one frame per model call. Real model on
  frames 6000-6029 in two chunks: video opened once, same 30/30 visibility as Colab. Tests: 400
  passed, 1 skipped.
- 2026-12-01: Half precision for the ball model on GPU (speed fix 4, numbers in "Pipeline speed").
  use_half_precision(device), BALL_HALF_PRECISION switch, autocast only when on CUDA. Tests: 404
  passed, 1 skipped (4 new in test_speed_fixes.py with a stand-in torch). Next: full-match run on
  Colab, compared with match 2 (full precision).
- 2026-12-01: Half precision kept after the full-match run (match 3 = same US Open video, compared
  with match 2). Ball 11.1 min (was 27.3), court 3.1. Colab's GPU time limit ended the session in
  players chunk 10; a new CPU-only session took the job over and resumed at chunk 10 (CPU fallback
  worked, ~6 min per 1,000 frames vs 15 s on GPU). Results: frames, court and players identical
  (players identical even for the CPU chunks); same 13 events, margins and close calls, same score.
  Ball: seen on the same frames except 17 of 12,207; positions within 2 px on 98% of shared frames;
  the 21 frames > 20 px apart are all in frames 11537-11585, after the last point (non-play
  footage that the bounce rules already discard). Bounces after the rules: 88 of 91 identical;
  2 moved by one frame (5222/5223, 7596/7597, up to 0.5 m), one in-court bounce lost (4400, end
  of a rally with no outcome judged) and one out bounce gained (11022, outcome not judged), so no
  event changed. No labels yet to say which version is more correct; revisit with the TS
  evaluation. BALL_HALF_PRECISION = False brings back full precision.
- 2026-12-02: Phase 5 (refinement 3; FR17.10, TS-10). Track schema v2: frames.is_play, court.held;
  read_track upgrades v1 files (is_play = True, held = False) so matches 1-3 and older Colab
  folders still load; ingestion writes is_play = True until classified. court.hold_court (court
  stage finalize; COURT_HOLD_S = 2.0): copies the last detected valid row of the same shot,
  valid = held = True, never across a cut, never chained past 2 s. app/pipeline/play.py: a shot is
  play when >= 3 s, detected (not held) court in >= 80% and both players in >= 70% of its frames
  (PLAY_MIN_* constants); mark_play rewrites frames.parquet as the new PLAY manifest stage
  (manifest v3), between players and bounce rules; UPSTREAM: play <- court, players; events <-
  play. Event engine: play_only drops hits and bounces outside play before building points.
  run_vision (CLI) runs the play step too. Contract JSON regenerated, contracts/README updated.
  On a scratch copy of match 3 (US Open, 49 shots): play shots have court 100% and players 96-100%,
  non-play shots 0% / 0%, so 19 shots are play; no court row needed holding (court gaps are only
  in non-play shots). Removed 1 hit and 2 bounces in shot 44 (a real 2.6 s piece of play, below
  the 3 s minimum; point 23, outcome not judged): 23 -> 22 points, same 13 events and score. The
  single-hit points (2, 4, 13, 22) are inside play shots, so Phase 5 does not remove them.
  Tests: 423 passed, 1 skipped (18 new in test_play.py; one new orchestrator test; frames/court
  fixtures and the manifest version updated).
- 2026-12-02: PLAY_MIN_DURATION_S 3.0 -> 1.0 (agreed with the user). Checked all 49 shots of the
  US Open video by eye (3 frames each): 48 of 49 right with 3 s; the one error was shot 44, a
  2.6 s main-camera shot that is the match point (court 100%, players 100%). Non-play shots are
  close-ups (13), low side-camera walking/serve shots (11), crowd (2), ball kid (1), side-camera
  serve at the start (1), handshake (1), end screen (1); no slow-motion replays in this video.
  With 1 s: 19 play shots, all 23 points kept, same 13 events and score. Known gap: a replay
  shown from the main camera would pass the court/player checks (not in this video). Tests:
  424 passed, 1 skipped (test_play thresholds now 0.9 s / 1.0 s / 2.6 s).
- 2026-12-02: First frontend + browser-playable overlay (the user asked for the overlay only for
  now, scoring views in the 60% milestone; Phase 6 on hold). Stack checked against SRS CON-5/UI-1
  and Scope: Python/FastAPI/PostgreSQL/WebSockets back end, React (JavaScript) + Tailwind + Axios
  front end (Vite). Back end: app/video_encode.py (ffmpeg H.264 yuv420p +faststart; ffmpeg from
  PATH or imageio-ffmpeg==0.5.1, added to requirements.txt); scripts/render_tracks.py writes mp4v
  to a side file then H.264 (--no-h264 keeps the old output, --data-dir added); app/overlay.py
  renders on the PC in a detached process (states missing/rendering/ready/failed, marker with pid,
  logs/overlay_<id>.log, failure reason from the log); media tokens (security.py: scope "media",
  one match, 240 min, refused as login tokens) because <video> cannot send headers (CI-6);
  /video and /overlay accept ?token= (deps.MediaMatch); new endpoints POST .../media_token, GET
  .../overlay/status, POST .../overlay (409 unless completed with tracks). Deviation from the
  brief's Phase 7 ("render step at the end of run_match"): rendered on the PC on demand, so the
  large overlay never travels through Google Drive. frontend/: Vite 7.3.8, React 18.3.1, React
  Router 7.18.5, Axios 1.21.1, Tailwind 3.4.17, Vitest 4.1.12 (npm audit: 0 vulnerabilities;
  .npmrc legacy-peer-deps for an npm 10 peer-resolution bug). Pages: sign in, sign up, pending,
  approvals (admin), my matches, upload (progress bar), match (WebSocket status + stage list,
  retry on failure, delete; overlay rendered automatically when completed and played with a
  media token). Session renewed every 5 min while active (SEC-6). Text labels on every badge
  (USE-2). Checked end to end on a scratch API (port 8001, own SQLite and data dir): US Open
  clip uploaded, match 3 tracks imported, overlay rendered by the API in 4.5 min (41 MB H.264,
  was 283 MB mp4v), served through the Vite proxy with Range (206, moov at the start), WebSocket
  through the proxy, no-token and media-token-as-login refused (401); a frame checked by eye.
  Tests: 438 passed, 1 skipped (14 new in test_overlay.py); frontend 13 passed.
- 2026-12-03: Fixed corrupted overlays (matches 4 and 5 played wrongly in the browser: frame 711
  shown at 0:14). Cause: React StrictMode runs page effects twice in development, so the match
  page sent two render requests at once; the API started two render processes, which wrote the
  same temporary files (render log: WinError 32 on the rename), leaving H.264 files with broken
  NAL units (match 5: 39 of 750 frames decodable). Fix: overlay.start_render checks and starts
  under a lock with the marker written before release; temporary files carry the process id
  (render_tracks .mp4v-<pid>, video_encode .encoding-<pid>); replace_when_free retries the final
  rename while Windows has the target open; the page asks for a render once per visit (useRef).
  Corrupted overlays of matches 4 and 5 deleted (re-made on opening); match 5 re-rendered from the
  CLI: 750/750 frames, 0 decode errors, frame 350 at 14.0 s. Tests: 441 passed, 1 skipped (3 new:
  five simultaneous requests start one render, rename retry, per-process temp names).
- 2026-12-03: Old vs new pipeline on the same 720p clip (usopen_final_1m00_720p.mp4, 750 frames,
  25 fps): match 100 (1 Dec code: full precision, court every frame, no play step) vs match 7
  (half precision, court every 10th frame, play step): same 17 model bounces and same 14 final
  bounces (incl. far-court 376, 441, 534, 600), ball seen 581 vs 579 frames (2 differ), same
  events (winners at 191 and 441). One difference: the serve hit at 525 is missing in match 7
  (13 vs 14 hits; no bounce or event changed; to look at with the event engine). video1_10s:
  match 1 (old) and match 6 (new) identical. The bounces missing in match 5 come from its 480p
  source (usopen_final_1m00.mp4, 854x480, 400 kb/s): around them the ball was seen on 1-4 of 7
  frames vs 6-7 of 7 in the 720p copy.
- 2026-12-03: Frontend fix: after an admin signed out on Approvals, the next (non-admin) user landed
  on "You don't have permission to view this page". Sign out now goes to /signin without
  remembering the page, and lib/format.landingPage sends non-admins to My matches whenever the
  remembered page is an admin page. Frontend tests: 15 passed (3 new).
- 2026-12-03: Phase 6 (player identity, refinement 4) moved to the 60% milestone by the user: it
  changes the scoring side only (GameState.near_player, player_at helper) and matters once the
  score and per-player views exist (60%). 30% = what is built now. README: context diagram and
  orchestration diagrams (Mermaid) added.
- 2026-12-03: Role screens from the SRS (user asked to implement each user type; agreed: all four
  role groups now, General/Coach/Broadcaster identical as in SRS Table 2.2). Migration 0004
  (tournaments.venue, unique name per organizer, matches.published_at; upgrade/downgrade/upgrade
  and `alembic check` clean). API: app/api/routes/tournaments.py (FR13, organizers only),
  app/api/match_views.py (shared search, round order, queue positions, tournament/owner names),
  admin account management (FR14.4) and publishing (FR15), public match + public overlay endpoints
  (FR3, FR4.1, FR4.6), match list order/mine. Frontend: top bar per role (UI-2), public matches and
  public match view, My Matches / All Matches table with search, status filter, sort, queue
  position and visibility, upload with match date and (organizers) tournament + round and "upload
  the next match" (FR6.3, FR6.4, FR6.7), Tournaments screen, Users & Approvals with type change,
  deactivate/reactivate, password reset, Publish screen; visibility badge on the match page (UI-3).
  End to end on a scratch API (port 8001): organizer and coach signed up and approved; organizer
  made "Islamabad Open" (duplicate name 409) and uploaded into it as semi-final (queue position 1);
  coach refused a tournament on upload (422) and the Tournaments API (403), admin too (403);
  admin uploaded, imported video1_10s tracks, published: anonymous public list and overlay (206)
  worked, the publish started the overlay render; deactivated coach refused at sign-in (403),
  reactivated (200); unpublish made the public page 404. Tests: 468 passed, 1 skipped (27 new in
  test_roles.py); frontend 20 passed (5 new). Not built: Evaluation tools (M16; 60% with EngineConfig).
