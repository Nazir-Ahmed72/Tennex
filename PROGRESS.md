# Tennex progress

Single place that records what is built, what remains and what was decided. Read this first in every
session and update it after every step (date, what changed, test result). Requirements live in
docs/Tennex_SRS.pdf and docs/Tennex_Scope.pdf; module numbers follow the scope (1-11).

Last full code review: 2026-11-30. Unit tests: 306 passed, 1 skipped (matplotlib not installed).

## How the pipeline runs today

Two CLI steps, no web app yet. Vision needs .venv-vision (numpy 1.26, opencv 4.11, torch) and the
TennisProject clone in third_party/; the web backend uses .venv (numpy 2, opencv 5).

    .venv-vision\Scripts\python scripts\run_vision.py --match-id N --video data\clips\x.mp4
    .venv-vision\Scripts\python scripts\run_events.py --match-id N
    .venv\Scripts\python scripts\render_tracks.py --match-id N

Results are files: data/raw/<id>/ (video copy), data/tracks/<id>/ (frames/ball/court/players
.parquet, manifest.json, chunks/, ball_model.parquet, bounce_report.json, events.jsonl,
gate_rejections.jsonl, game_states.jsonl), data/media/<id>/tracks_overlay.mp4. Frames are never
stored as images; the video is decoded on the fly. CPU speed: about 2 h for a 30 s 720p clip, so
heavy runs go to Colab T4 (notebooks/).

## Module status

| Module | Status | Notes |
|---|---|---|
| 1 Ingestion | Mostly done | Local file copy, exact frame count, PySceneDetect cuts -> frames.parquet. Missing: upload/yt-dlp intake in code, input validation, DB link. |
| 2 Ball + bounce | Done | TrackNet + CatBoost (TennisProject weights), jump filter, gap interpolation, velocity, bounce_rules.py (hits, R1-R5, undo). Detection rate 62-84%; accuracy vs labels not measured. |
| 3 Court | Done | 14 keypoints, pixel->metre homography, reprojection validity, net line. Missing: FR17.10 hold last homography 2 s. |
| 4 Players | Done | YOLOv8s + ByteTrack, one player per half. player_id is fixed by half (TODO), not swapped at change of ends. |
| 5 Scoring FSM | Done | Full ITF rules, tiebreaks, serve rotation, change of ends, replay with manual corrections. |
| 6 Event engine | Implemented, low recall | Ace, fault, double fault, net fault, winner, unforced error, gatekeeper, in/out with uncertainty and close_call flag. Missing: LET/net contact, in_out_call emission, replay/non-play filter. Match 6 (90 s): 1 event. |
| 7 Commentary | Not started (deferred) | Only config keys (Anthropic and Groq). |
| 8 TTS | Not started (deferred) | Only config keys (Coqui, ElevenLabs). |
| 9 Web app | In progress | Phase 1 done: DB schema (migration 0002). Phase 2 done: FastAPI app factory, JWT auth (sign-up, sign-in with lockout, me, refresh), admin approvals, role and ownership checks, create_admin CLI. Phase 3 done: upload (streamed, MP4 <= 4 GB, OpenCV check, job queued), own/admin/public lists, delete, events, game states, video and overlay with Range. Next: worker + orchestrator (Phase 4); uploads stay queued until then. No frontend yet. |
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
| POST /api/matches (multipart) | signed in | FR6.1-6.6, SEC-10: video (.mp4, <= 4 GB, must decode in OpenCV), player1/2_name (2-60, required), title (default "P1 vs P2"), surface, best_of 3/5, match_date (not future), tournament_id + round (organizer's own tournament, or admin) |
| GET /api/matches?q=&status= | signed in | FR5.1-5.3, FR1.4: own matches, admin all; search title/players; newest first |
| GET /api/matches/public?q= | anyone | FR3, FR22.9, FR22.10: visibility public only; no owner or error fields |
| GET /api/matches/{id} | owner or admin | SEC-1, FR22.7; anyone else gets the same 404 as a missing match (FR22.8) |
| DELETE /api/matches/{id} | owner or admin | DB cascade + storage.delete_match_files; 409 while its job is running |
| GET /api/matches/{id}/events | owner or admin | Event contracts by t_ms; events replaced by a manual correction left out |
| GET /api/matches/{id}/game_states | owner or admin | [{t_ms, state: GameState}] by t_ms |
| GET /api/matches/{id}/video, /overlay | owner or admin | FileResponse with HTTP Range (206/416), path must stay inside DATA_DIR |

Upload details: the file is copied 1 MB at a time to data/raw/<id>/video.mp4 (written as .part and
renamed after the OpenCV check; the original name is kept in source_uri). fps, size and an
estimated duration come from the header; the exact frame_count is set by Module 1 in the worker.
The match is created Registered, then set Queued with a queued job (app/jobs.py); nothing is
left behind when validation fails. app/jobs.start_worker_if_idle is the Phase 4 hook (it only
logs for now). If data/raw|tracks|media/<new id> already exists (CLI runs before the database was
used, e.g. ids 1-6 on the dev machine), those folders are moved to data/orphans/<area>_<id>_<time>
so old tracks are never resumed as if they belonged to the new upload.
Public viewing of a match's video, events and score without sign-in (FR4, FR22.9) is not built:
every per-match endpoint is owner/admin only until the 60% milestone.

Errors are `{"detail": {"code", "message"}}`. A wrong role gets 403 "You don't have permission to
view this page" (FR22.11); 422 validation errors name every invalid field (USE-3). The account is
re-read on every request, so deactivation takes effect at once. Not built yet (FR14.4): change
account type, deactivate/reactivate, admin password reset, admin creating further admins.

## Architecture refinements (agreed 2026-11-30)

1. API process (.venv, FastAPI) and worker process (.venv-vision) talk only through the DB and data/.
   jobs table; API starts scripts/worker.py with subprocess; worker reports progress to the DB.
   scripts/import_tracks.py imports results processed on Colab.
2. One orchestrator run_match(match_id); manifest stages extended with BOUNCE_RULES, EVENTS
   (later COMMENTARY, REPORT, HIGHLIGHTS).
3. Play/non-play: hold last valid homography up to 2 s (FR17.10) and add is_play to frames.parquet
   (track schema v2); event engine ignores non-play frames (TS-10).
4. Player identity from the FSM: court_half is the fact in players.parquet; add near_player to
   GameState; per-player views join on game states (FR17.13).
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

- 30% (SDS presentation): Modules 1-6 working end to end; refinements 1-6; FastAPI with signup,
  admin approval, login, upload, jobs + worker, match status page; React + Tailwind basic UI;
  PostgreSQL through Alembic; overlay video playable in browser.
- 60%: refinements 7-10; dashboard (score, event log, close calls, ball placement, coverage);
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
