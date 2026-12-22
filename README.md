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

To deploy to the live Pi, run [deploy.sh](deploy.sh) from the repo root:

```sh
./deploy.sh                              # the committed files (HEAD)
./deploy.sh --wip protein-loadout.html   # HEAD plus your uncommitted copy of each named file
./deploy.sh --wip                        # HEAD plus every uncommitted change, after you confirm
./deploy.sh --full                       # compare and send every file, e.g. after editing on the Pi
```

Each deploy leaves the Pi matching a complete snapshot, whatever it had before.
Plain `./deploy.sh` ignores uncommitted edits, including other people's. `--wip`
lets you test on the phone before committing. Name files relative to the repo
root.

The Pi's `deploy-version.json` records the commit and `--wip` files it runs. A
deploy sends only the files that changed since that commit, plus the Pi's last
`--wip` files and the new ones, so a small change uploads in a few seconds.
When the Pi's commit is unknown here, or with `--full`, every file is compared
by checksum.

First it backs up the Pi's live storage, scale readings, and desk-water state
under `~/protein-deploy-backups/`. Replaced files go into that backup. So do
files the previous deploy installed that the new snapshot no longer has. Files
the Pi created, such as `data/` storage, are never touched. Local secrets,
agent notes and `data/backups` are never sent.

After a plain `./deploy.sh`, the script pushes HEAD to `forgejo`, then moves
the Pi checkout's git to that commit with `git fetch` and `git reset`. The files
are already deployed, so `git status` on the Pi comes back clean. Then it
pushes to the other remotes. A `--wip` deploy doesn't push and leaves the Pi's
git alone.

The Pi doesn't use git for the site. `deploy-version.json` records the commit
and any WIP files, and the site's version label shows them. A WIP deploy is
versioned by its deploy time. Deploying doesn't commit or push; push to your
remotes yourself.

It tells you to reload the site and warns when the running Python server needs
a restart. It doesn't restart the server itself.

The protein server exposes the filtered water/mass export at
`https://protein.proovd.com/api/protein-water-mass.csv`, alongside
`/api/protein-weigh-ins.csv` and `/api/protein-bodyweight-kcal.csv`.
These read-only feeds use the last synced data.
The water/mass CSV includes every exportable row, oldest timestamp first.

For pantry-derived water, use the Hydration row's edit button to set the start
time and an optional duration in minutes. The start time also updates the
pantry log. The water/mass CSV can then carry `timestamp`, `water_ml`, and
`duration_minutes` on one row. To estimate intake over time, distribute the
water evenly from `timestamp` through the specified duration. With a blank
duration, treat it as a single intake at `timestamp`.

`/api/cs10e-impedance.csv` and `/api/protein-weigh-ins.csv?raw=1` retain individual readings.
For analysis, skip rows with `ignored=1`. The flag follows Hydration's ignore
and include choices and automatic scale exclusions. The JSON weigh-in feed
uses a boolean `ignored` field.

### CS10E water estimates

The CS10E measures impedance `Z` in Ω at 20 and 100 kHz for each arm, each leg,
and the trunk. Whole-body impedance approximates a hand-to-foot path by adding
the trunk impedance to the mean arm impedance and mean leg impedance.

- **Whole-body water (L)** uses the men's equation from
  [Sun et al. (2003)](https://doi.org/10.1093/ajcn/77.2.331), with height `H`
  in cm and corrected body mass `W` in kg. Interpolate each segment to 50 kHz
  before combining the five segment values. Use the resulting impedance as an
  approximation of the equation's 50 kHz resistance input. The `±` on grouped
  readings shows the standard error across repeated step-ons.

  ```text
  a = ln(50/20) / ln(100/20)
  Z50_segment = Z20_segment^(1 − a) · Z100_segment^a
  TBW = 1.203 + 0.449 · H²/Z50_whole_body + 0.176 · W
  ```

- **Impedance ratio** shows the change in the unitless whole-body ratio
  `Z100/Z20` from the mean of the baseline ratios. Frequency ratios can track
  changes in how the body conducts current and are sensitive to posture.
  [De Lorenzo et al. used 5 and 100 kHz to study fluid shifts](https://doi.org/10.1159/000177974).
  Their [extracellular water equation](https://doi.org/10.1152/jappl.1997.82.5.1542)
  requires zero-frequency resistance, which the CS10E's two impedance
  magnitudes cannot determine on their own.
- **Arms and legs** show relative changes in the conducting volume index
  `segment_length²/Z100`. With length held constant, each side's change is
  `100 · (mean baseline Z100 / current Z100 − 1)`. The log averages the two
  sides for each limb pair. Published models for absolute segment volumes
  use measured lengths and segment-specific resistivity.
  [Zhu et al. (2006)](https://doi.org/10.1152/japplphysiol.00669.2005)

The baseline uses up to the earliest seven logging days with a complete,
user-selected morning impedance reference. The morning reading must be before
local noon and outside the night reference context. Each day counts once.
The readouts show changes as soon as one reference qualifies. After seven
qualify, newer references leave the baseline in place. Editing or backfilling
one of the earliest qualifying references recalculates it.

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
