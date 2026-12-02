# Tennex

**AI analytics for broadcast tennis video.** Tennex takes a recorded singles match from one
broadcast camera. It tracks the ball, the court and both players frame by frame, detects match events
(aces, faults, double faults, net faults, winners, unforced errors, in/out calls) and keeps the
score with full ITF rules. It runs on pretrained models only: nothing is trained or fine-tuned.

Final Year Project, COMSATS University. Requirements: [SRS](docs/Tennex_SRS.pdf) ·
[Scope](docs/Tennex_Scope.pdf) · current status: [PROGRESS.md](PROGRESS.md).

---

## Contents

- [Status](#status)
- [How it works](#how-it-works)
- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [Setup (Windows)](#setup-windows)
- [Running the pipeline](#running-the-pipeline)
- [Running on Google Colab](#running-on-google-colab)
- [Tests](#tests)
- [Data contracts](#data-contracts)
- [Pretrained models and credits](#pretrained-models-and-credits)

---

## Status

| Module | Status |
|---|---|
| 1 Ingestion (frames, camera cuts) | Mostly done |
| 2 Ball tracking + bounce detection | Done |
| 3 Court keypoints + homography | Done |
| 4 Player detection + tracking | Done |
| 5 Scoring state machine (ITF rules, tiebreaks) | Done |
| 6 Event engine (serve faults, aces, winners, errors, in/out) | Implemented, recall still low |
| 9 Web app (FastAPI + React) | In progress: database, API, sign-in, approvals, upload, background processing and a first React UI (upload, live status, overlay video) done; score and events views next |
| 7 Commentary, 8 Text-to-speech, 10 PDF report, 11 Highlights | Planned |

[PROGRESS.md](PROGRESS.md) has the detailed status, the agreed architecture and the milestone plan.

**Technology** (as specified in the SRS, CON-5 and UI-1, and the Scope): back end in Python with
FastAPI, PostgreSQL and WebSockets; front end in React (JavaScript) with Tailwind CSS and Axios,
built with Vite.

## How it works

```
video ─► 1 Ingestion ─► 2 Ball (TrackNet) ─► 3 Court (14 keypoints) ─► 4 Players (YOLOv8 + ByteTrack)
            │                 │ bounces (CatBoost + rules)   │ pixel → metre homography
            ▼                 ▼                               ▼
                    Parquet tracks in data/tracks/<match_id>/
                                     │
                                     ▼
                  6 Event engine ─► 5 Scoring FSM ─► events.jsonl, game_states.jsonl
                                     │
                                     ▼
                        overlay video in data/media/<match_id>/
```

- **Stored tracks, not frames.** Each stage writes one validated Parquet file per track (ball,
  court, players, frames), and the video is decoded on the fly. A finished stage is never run
  again; an interrupted run continues from its last checkpoint (`manifest.json`).
- **Two Python environments.** The vision models need numpy 1.x and torch, while the web backend
  uses numpy 2. They stay in separate virtual environments and share data only through the
  database and the `data/` folder:

  | Environment | Used for | Key packages |
  |---|---|---|
  | `.venv` | Web API, database, tests, rendering | FastAPI, SQLAlchemy, Alembic, numpy 2, OpenCV 5 |
  | `.venv-vision` | Running the models | torch, ultralytics, catboost, numpy 1.26, OpenCV 4.11 |

- **Database.** PostgreSQL through SQLAlchemy 2 and Alembic migrations. Tests use a temporary
  SQLite file.

## Repository layout

```
backend/
  app/
    config.py          settings from .env (the only place that reads the environment)
    contracts/         data contracts (pydantic): tracks, events, game state, messages, manifest
    db/                ORM models, sessions, migrations runner, contract <-> row conversion
    pipeline/          Modules 1-6: ingestion, ball, court, players, bounce rules, events, scoring
    storage.py         every path under data/ comes from here
  migrations/          Alembic migrations (0001, 0002, ...)
  tests/               pytest suite
  requirements.txt            web environment (.venv)
  requirements-vision.txt     vision environment (.venv-vision)
  requirements-dev.txt        pytest, httpx, ruff
contracts/             contract documentation and generated JSON Schemas
scripts/               command-line entry points (run_vision, run_events, render_tracks, ...)
notebooks/             Google Colab notebooks for GPU runs
docs/                  SRS and scope documents; processing.md (local vs Colab processing)
models/                pretrained weights (not in git, see models/README.md)
data/                  videos, tracks, media (not in git)
third_party/           cloned reference repositories (not in git)
frontend/              React + Vite + Tailwind web app (sign-in, approvals, upload, status, overlay video)
```

## Requirements

- Windows 10/11 (the commands below use Windows paths; WSL and Docker are not needed)
- Python 3.10 or newer
- PostgreSQL 15+ (SQLite works for quick local tries)
- Git
- An NVIDIA GPU is optional. On CPU a 30 s 720p clip takes about 2 hours, so long videos are
  better processed on Google Colab.

## Setup (Windows)

All commands run from the repository root in PowerShell.

### 1. Clone the repository

```powershell
git clone https://github.com/Nazir-Ahmed72/Tennex.git
cd Tennex
```

### 2. Web environment (`.venv`)

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r backend\requirements-dev.txt
```

### 3. Vision environment (`.venv-vision`)

```powershell
python -m venv .venv-vision
.venv-vision\Scripts\python -m pip install -r backend\requirements-vision.txt
```

For a CUDA GPU, install the CUDA build of `torch` and `torchvision` first
(see [pytorch.org](https://pytorch.org/get-started/locally/)).

### 4. Reference code and model weights

The ball and bounce model code comes from TennisProject, which has no licence file. For that
reason it is cloned locally instead of being copied into this repository:

```powershell
git clone https://github.com/yastrebksv/TennisProject.git third_party\TennisProject
git -C third_party\TennisProject checkout b7552e955253c008c7612298cb40694682a74ef9
```

Download the weight files listed in [models/README.md](models/README.md) into `models/`.
`yolov8s.pt` downloads itself on the first run.

### 5. Database

Create the database and a user in PostgreSQL (for example with `psql -U postgres`):

```sql
CREATE USER tennex WITH PASSWORD 'choose-a-password';
CREATE DATABASE tennex OWNER tennex;
```

### 6. Configuration (`.env`)

```powershell
copy .env.example .env
```

Then edit `.env`. The main keys:

| Key | Meaning |
|---|---|
| `DATABASE_URL` | `postgresql+psycopg://tennex:<password>@localhost:5432/tennex` (or the default SQLite file) |
| `DATA_DIR`, `MODELS_DIR`, `LOG_DIR` | folders, relative to the repository root |
| `DEVICE` | `auto`, `cpu` or `cuda` |
| `CORS_ORIGINS` | origins allowed to call the API (the Vite dev server) |
| `JWT_SECRET` | signs the login tokens: at least 32 random characters (generate it as shown below) |
| `JWT_EXPIRE_MINUTES` | a session ends after this many minutes without activity (default 30) |
| `PROCESSING_MODE` | `local` (this PC, default) or `colab` (Google Colab); see [docs/processing.md](docs/processing.md) |
| `EXCHANGE_DIR` | the Google Drive folder shared with Colab, e.g. `G:\My Drive\Tennex_gpu` (needed in colab mode) |
| `VISION_PYTHON` | Python of the vision environment, used to start the worker (default `.venv-vision/Scripts/python.exe`) |

Generate a `JWT_SECRET` with:

```powershell
.venv\Scripts\python -c "import secrets; print(secrets.token_urlsafe(48))"
```

`.env` is never committed. The commentary and voice keys (Anthropic, Groq, ElevenLabs) are for
later modules and can stay empty.

### 7. Create the tables

```powershell
cd backend
..\.venv\Scripts\alembic upgrade head
cd ..
```

### 8. Create the first administrator

```powershell
.venv\Scripts\python scripts\create_admin.py --email you@example.com --username admin --full-name "Your Name"
```

The script asks for the password twice. Everyone else signs up in the app and waits for this
administrator to approve them.

### 9. Start the API

```powershell
cd backend
..\.venv\Scripts\uvicorn app.main:create_app --factory --reload
```

The API applies any pending migrations when it starts. Check it at
<http://127.0.0.1:8000/api/health>; the interactive API docs are at <http://127.0.0.1:8000/docs>.

### 10. Start the web app

Needs Node.js 20.19+ or 22.12+. In a second PowerShell window:

```powershell
cd frontend
npm install
npm run dev
```

Open <http://localhost:5173> and sign in with the administrator from step 8. The development server
forwards `/api` and `/ws` to the API on port 8000, so both must be running.

In the app: **Upload match** → the match page shows the live processing progress → when it is
completed the page draws the **overlay video** on this PC (about as long as the video itself, e.g.
5 minutes for a 4-minute clip) and plays it in the browser. The overlay is converted to H.264 with
ffmpeg; if ffmpeg is not installed, the `imageio-ffmpeg` package from `backend\requirements.txt`
provides it.

## Running the pipeline

### Through the web app

Upload a match (`POST /api/matches`, or the upload page once the frontend exists). The API queues
it, and the match is processed **on this PC or on Google Colab**, depending on `PROCESSING_MODE` in
`.env`. See [docs/processing.md](docs/processing.md) for how to switch between the two. Either
way, the events and score end up in the database. Matches are processed one at a time, oldest
first, and `/ws/matches/<id>` streams the progress.

In local mode the API starts `scripts/worker.py` in `.venv-vision`, whose output goes to
`logs/worker_<id>.log`. To process a match again by hand, for example after fixing a problem:

```powershell
.venv-vision\Scripts\python scripts\worker.py --match-id 1
```

### From the command line (development)

Give every video its own match id. Results go to `data/tracks/<match_id>/` and
`data/media/<match_id>/`.

```powershell
# Modules 1-4: frames, ball, bounces, court, players  ->  Parquet tracks
.venv-vision\Scripts\python scripts\run_vision.py --match-id 1 --video data\clips\my_clip.mp4

# Modules 6 + 5: events and score  ->  events.jsonl, game_states.jsonl
.venv-vision\Scripts\python scripts\run_events.py --match-id 1 --best-of 3

# Overlay video to check the result by eye  ->  data/media/1/tracks_overlay.mp4
.venv\Scripts\python scripts\render_tracks.py --match-id 1
```

Running the same `run_vision.py` command again resumes where it stopped. Other useful scripts:

| Script | Purpose |
|---|---|
| `scripts/refine_bounces.py --match-id N [--undo]` | apply or undo the bounce rules without re-running any model |
| `scripts/export_contracts.py` | regenerate `contracts/json/` after a contract change |

## Running on Google Colab

CPU processing is slow (about 40 minutes for a 10 s clip), so real matches are processed on
Colab's free T4 GPU:

- **Automatic (colab mode, recommended):** set `PROCESSING_MODE=colab` and `EXCHANGE_DIR` in
  `.env`, then run [notebooks/colab_runner.ipynb](notebooks/colab_runner.ipynb) in Colab. Your PC
  sends each upload to Colab through a Google Drive folder and imports the results by itself.
  Setup, switching and troubleshooting: [docs/processing.md](docs/processing.md).
- **By hand:** process a video with the notebook's optional cells 5–7, copy the resulting
  `data/tracks/<id>/` folder to the PC, and import it into a match uploaded in the app. Every
  track is checked against the data contracts before anything is changed:

  ```powershell
  .venv\Scripts\python scripts\import_tracks.py --match-id 7 --from C:\path\to\tracks\3
  ```

The older notebooks in `notebooks/` (`colab_vision.ipynb` and the `colab_update_*` ones) are from
before colab mode and are kept for reference.

## Tests

```powershell
cd backend
..\.venv\Scripts\python -m pytest
..\.venv\Scripts\ruff check .
```

The tests never touch `data/` or your real database: each one uses a temporary folder and SQLite
file. One test is skipped when matplotlib is not installed.

Front-end tests (Vitest), from a PowerShell window opened at `E:\...` (Vitest fails with "Cannot read
properties of undefined (reading 'config')" when the drive letter in the current path is lower case,
as in some editor terminals):

```powershell
cd frontend
npm test
```

## Data contracts

Modules exchange data only in the formats defined in `backend/app/contracts/` and documented in
[contracts/README.md](contracts/README.md). Those formats cover the coordinate conventions, the
Parquet track columns, and the Event, GameState, WebSocket message and run manifest schemas.
Tracks are always written and read through `write_track()` / `read_track()`, which validate every
file.

## Pretrained models and credits

| Task | Model | Source |
|---|---|---|
| Ball tracking | TrackNet | [yastrebksv/TrackNet](https://github.com/yastrebksv/TrackNet) |
| Bounce detection | CatBoost bounce model | [yastrebksv/TennisProject](https://github.com/yastrebksv/TennisProject) |
| Court keypoints | TennisCourtDetector | [yastrebksv/TennisCourtDetector](https://github.com/yastrebksv/TennisCourtDetector) |
| Players | YOLOv8s (COCO) + ByteTrack | [Ultralytics](https://github.com/ultralytics/ultralytics) |
| Camera cuts | PySceneDetect | [Breakthrough/PySceneDetect](https://github.com/Breakthrough/PySceneDetect) |

Match footage is used for academic evaluation only and is never committed to this repository.
