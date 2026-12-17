# workout_recorder
> [!WARNING]
> ⚠️ **AI-gerenated Document:**

Small local workout tracker in plain HTML, CSS, and JavaScript.

## What it does

- logs workouts, exercises, and sets in one page
- supports straight sets, ladders, weighted sets, and timed sets
- runs a rest timer automatically
- lets you repair workout start/end times after the fact
- lets you edit the saved exercise library in Settings and export it as JS
- can store data locally in the browser, or through a local shared server
- exports plain text, CSV, and full backups

## Open it

Open [workout-recorder.html](workout-recorder.html) in a browser.

No build step is required.

If you only open the HTML file directly, the app uses browser storage. That is
fine for one browser on one machine, but it is not shared and does not update a
canonical data file on disk.

For shared local use, run the Python server and open the site through it. The
server should own the data file on disk so every browser sees the same workout
data.

## Files

- [workout-recorder.html](workout-recorder.html): page shell and CSS
- [workout-recorder.js](workout-recorder.js): app state, actions, storage, import/export, boot
- [workout-render.js](workout-render.js): main screen rendering
- [workout-sheets.js](workout-sheets.js): overlay sheets and sheet-only helpers
- [data/workout-exercises.js](data/workout-exercises.js): static exercise library defaults
- [data/workout-library.tsv](data/workout-library.tsv): editable exercise library for shared-server use
- [workout-sample.js](workout-sample.js): sample workout loaded from the empty state
- [claude_changelog.md](claude_changelog.md): development history
- [AI_AGENT_SESSIONS.md](AI_AGENT_SESSIONS.md): AI-assisted work streams and context anchors
- [src/wii/README.md](src/wii/README.md): Wii Balance Board setup, recording, and Pi deploy

## Data

- direct-file use stores data in browser local storage
- shared use should store data through the local Python server
- shared server use stores the TSV backup format as the canonical data file in
  `data/workout-data.tsv`
- shared server use stores the editable exercise library separately in
  `data/workout-library.tsv`
- full backups are text files produced by the app
- backup text format is meant for round-tripping, not for hand editing
- manual full backups include the exercise library; routine server saves keep it out of `data/workout-data.tsv`
- workout library defaults come from `data/workout-exercises.js`; shared-server edits persist to `data/workout-library.tsv`
- the sample workout is separate from the editable exercise library and lives in `workout-sample.js`

## Local server direction

Use Python for the local/RPi server unless there is a specific reason to keep a
compiled C daemon. Python's standard library serves the files, disables browser
caching, and handles the simple data-file operations this app needs:

- `GET /api/workout-data` returns the current TSV data file
- `PUT` or `POST /api/workout-data` writes a new TSV body to a temporary file
- `GET /api/workout-library` returns the current exercise library TSV
- `PUT` or `POST /api/workout-library` writes a new library TSV body to a temporary file
- the previous TSV is rotated to a backup
- the temporary file is renamed into place atomically

The C server in [src/workout-server.c](src/workout-server.c) is optional
experimental work. It does not need to replace the Python server just to move
from JSON storage to TSV storage.

## Publish the served checkout

Commit the files you want to publish, then run [deploy.sh](deploy.sh):

```sh
./deploy.sh
```

The script pushes `forgejo` first, runs
`ssh -t rpi 'cd dev/norcalisthenics && git pull --ff-only'`, then pushes every
other remote. Like `git pushall`, it reads the push list from `git remote` and
uses short SSH timeouts for Git pushes, so configured remotes stay in sync.
A failed Forgejo push or server pull stops deployment. After the pull, every
remaining remote is attempted; any failed push makes the script exit with a
failure status. Git handles local changes and branch divergence normally,
without automatic stashing or resetting. The script also works when invoked
from another local directory.

This publishes committed changes across the repository. The protein and workout
pages use the server checkout directly, so reload the browser after deployment.
Changes to `shared-server.py` also require restarting that server process.

For a quick test on the live site without a commit, push, or pull, run
`./deploy.sh --working-tree`. It backs up the Pi's live storage, scale readings,
and desk-water state under `~/protein-deploy-backups/`, then copies only files
that differ from local `HEAD` and new, non-ignored files. Committed changes are
not sent by this mode. It saves replaced files alongside the data archive
and does not upload live data or propagate deletions. The live site still uses
its regular database, so actions taken while testing can change it.

This mode leaves uncommitted changes in the Pi checkout. Before returning to a
normal deploy, review `git status` on the Pi and stash or restore only the test
files that would block the pull. A local commit and push do not clean up the
Pi's working tree.

The protein server exposes the filtered water/mass export at
`https://protein.proovd.com/api/protein-water-mass.csv`, alongside
`/api/protein-weigh-ins.csv` and `/api/protein-bodyweight-kcal.csv`.
These read-only feeds use the last synced data.

`/api/cs10e-impedance.csv` and `/api/protein-weigh-ins.csv?raw=1` retain individual readings.
For analysis, skip rows with `ignored=1`. The flag follows Hydration's ignore
and include choices and automatic scale exclusions. The JSON weigh-in feed
uses a boolean `ignored` field.

### Log water from a LAN service

Send `text/csv` to `POST /api/water-intake` using the Pi's normal LAN URL.
Set `source` once in the URL. Add `session_id` only if you want a separate
Hydration row for the same source on the same logging day. It defaults to
`default`.

```sh
curl 'https://protein.proovd.com/api/water-intake?source=Desk%20water' \
  -H 'Content-Type: text/csv' --data-binary @sips.csv
```

```csv
id,timestamp,water_ml
sip-42,2026-12-16T10:24:06-06:00,18.5
sip-43,2026-12-16T10:29:14-06:00,12
```

Give each sip a stable ID unique to its source. Reuse it on retries. The
CSV receipt reports `added` and `duplicates`. HTTP 201 means at least one sip
was added. HTTP 200 means all sips were duplicates. Errors are plain text.
The water/mass CSV includes the individual timestamps, `source`, `session_id`,
and `water_ml`.

## Editing notes

- code style is procedural and intentionally old-school
- plain script tags, no modules
- `render` code lives in `workout-render.js`
- overlay form code lives in `workout-sheets.js`

## Repo notes

- `.codex` is ignored
- `data/backups/` currently holds sample backup files, not app code
- runtime data files such as `data/workout-data.tsv` are
  ignored because they are machine-local user data, not source
- `data/workout-library.tsv` is tracked because it is shared structure, not the personal workout log
