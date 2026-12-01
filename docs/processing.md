# Where matches are processed: local or Google Colab

Tennex can process an uploaded match in two places. You choose with **one line in `.env`**.

| Mode | Where the pipeline runs | Good for |
|---|---|---|
| `local` (default) | this PC, `scripts/worker.py` in `.venv-vision` | short test clips; no internet needed |
| `colab` | Google Colab's free GPU, through a shared Google Drive folder | real matches (a 10 s clip takes about 40 min on the CPU) |

Everything else (website, sign-in, database, files in `data/`) always stays on your PC. Only the
heavy pipeline moves. Colab never connects to your database: it only exchanges files with your PC
through Google Drive, and your PC loads the results into the database itself.

## Switching (quick reference)

**To Colab:** in `.env` set

```
PROCESSING_MODE=colab
EXCHANGE_DIR=G:\My Drive\Tennex_gpu
```

restart the API, then open `notebooks/colab_runner.ipynb` in Colab and run cells 1 to 4.

**Back to local:** in `.env` set

```
PROCESSING_MODE=local
```

and restart the API. Keep `EXCHANGE_DIR` in `.env`: then a match that is already on Colab still
finishes and is imported; only new matches run locally.

The API log says which mode is active when it starts, e.g.
`Processing mode: colab (exchange folder G:\My Drive\Tennex_gpu)`.

## What happens to matches when you switch

Each job remembers where it started (`jobs.runner` in the database), so switching never disturbs a
job that is under way.

| Situation | colab -> local | local -> colab |
|---|---|---|
| Queued, not started yet | runs on this PC | goes to Colab |
| Already sent to Colab | finishes on Colab and is imported (needs `EXCHANGE_DIR` set) | - |
| Running on this PC | - | keeps running here to the end |
| Finished | untouched | untouched |

A match never moves to the other place by itself. If the place it needs is not available (no
`.venv-vision` in local mode; Drive folder missing in colab mode) it simply stays queued and the
API log says why.

**Move one match from Colab to this PC** (e.g. Colab is not available today):
`POST /api/matches/{id}/process_locally`. Colab is told to stop, and the match starts again from the
beginning on this PC. It also works for a failed match.

## One-time setup for colab mode

1. **Google Drive for desktop** on the PC, signed in with the account you use for Colab.
   *My Drive syncing options*: **Stream files**, drive letter **G**. Do not add any folder under
   *My Laptop*.
2. In File Explorer create `G:\My Drive\Tennex_gpu\models\` and copy the four model files from the
   project's `models\` folder into it: `ball_track_model.pt`, `bounce_model.cbm`, `court_model.pt`,
   `yolov8s.pt`.
3. Right-click `G:\My Drive\Tennex_gpu` -> **Offline access -> Available offline**, so results from
   Colab are downloaded to the PC automatically.
4. Push your latest code to GitHub (Colab downloads it from there).
5. In Colab: **File -> Open notebook -> GitHub**, enter the repository, open
   `notebooks/colab_runner.ipynb`, then **Runtime -> Change runtime type -> T4 GPU**.

## Processing a match in colab mode

1. Upload the match in the app as usual.
2. The status page shows *Sending the video to Google Drive for Colab*, then
   *Waiting for Colab: open the Tennex Colab notebook and run it*.
3. In Colab run cells 1 to 4. Cell 4 keeps running and takes every match the PC sends, one at a
   time, oldest first. Keep the tab open and the PC on (or start the API again later: results that
   arrived meanwhile are imported then).
4. The status page follows Colab's stages (ball, court, players, ...), then shows
   *Colab finished; receiving the results from Google Drive*, then the match is completed with its
   events and score. The job's folder on Drive is deleted after a successful import.

If Colab disconnects: click *Reconnect* and run cells 1 to 4 again. The match continues from the
last finished chunk. If a match fails, the status page shows the stage and reason; **Retry**
(`POST /api/matches/{id}/retry`) sends it again and Colab resumes from where it stopped.

## How the PC and Colab talk (for reference)

Through files in `Tennex_gpu/jobs/match_<id>/`, each written by one side only:

| File | Written by | Meaning |
|---|---|---|
| `data/raw/<id>/video.mp4` | PC | the video |
| `job.json` | PC | "please process this match" (with the video's size) |
| `claimed.json` | Colab | "I have started it" |
| `progress.json` | Colab | current stage and progress, refreshed at least once a minute |
| `done.json` | Colab | finished: ok (with every result file and its size) or the error |
| `cancel` | PC | "stop, this match is not needed any more" |
| `data/tracks/<id>/` | Colab | the results, same layout as `data/tracks/` on the PC |

Google Drive syncs files in any order, so each side checks sizes before trusting a file: Colab
starts only when the whole video has arrived, and the PC imports only when every result file listed
in `done.json` has arrived. The code: `backend/app/exchange.py` (the file format),
`backend/app/sync_agent.py` (PC side, runs inside the API), `backend/app/colab_worker.py` (Colab
side), `backend/app/runners/` (local and colab runners).

## Troubleshooting

| What you see | What to do |
|---|---|
| Match stays *Waiting in the processing queue* | Another match is running (one at a time), or the mode's requirement is missing: check the API log line `stays queued`. |
| Status stays *Waiting for Colab* | Run the Colab notebook (cells 1-4). Check that cell 3 lists the 4 model files. |
| Colab cell 4 prints *waiting for the video to finish syncing* | Google Drive for desktop is still uploading the video: check its taskbar icon. |
| Status stays *receiving the results* | Drive for desktop is still downloading; check its icon and that `Tennex_gpu` is *Available offline*. After 2 hours the match fails with a message. |
| API refuses to start: `PROCESSING_MODE=colab needs EXCHANGE_DIR` | Add `EXCHANGE_DIR=G:\My Drive\Tennex_gpu` to `.env`. |
