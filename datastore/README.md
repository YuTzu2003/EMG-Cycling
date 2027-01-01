# EMG DataStore

A web platform for recording sessions that combine **video, EMG and resistance (pedal) data**.
Upload a ZIP, and every record in it (**datetime + subject ID**) is stored, processed, and can be
searched, played back with video and signals in step, analysed and downloaded.

| Part | Used for |
|---|---|
| **PostgreSQL** | subjects, records, files, jobs, results (ordinary tables) |
| **TimescaleDB** | the time series: `emg_sample`, `emg_feature`, `resistance_sample` (hypertables, `time_bucket`, compression) |
| **Redis** | the job queue, live progress, worker heartbeat, cache of viewer data |
| **Python** | Flask + waitress (web), a worker process, NumPy / SciPy / pandas (signal processing) |
| **ffmpeg** (optional) | video details and a browser-friendly H.264 copy of videos a browser cannot play |
| Disk (`storage/`) | the uploaded ZIPs and every raw file, unchanged, with SHA-256 checksums |

Everything runs natively on Windows 11 (no Docker). The pages need no internet connection.

## 1. Install (Windows 11, once)

Needed first: **Python 3.10+**, **PostgreSQL 16 or 17 with the TimescaleDB extension**, and
**Redis** (on Windows: Memurai, which runs as a service on port 6379). ffmpeg is optional
(`winget install Gyan.FFmpeg`, then open a new terminal).

Then, in this folder:

```
setup\setup_windows.bat
```

It installs the Python packages, creates the database `emg_datastore` with the roles `emg` and
`emg_ro` and the TimescaleDB extension (it asks for the `postgres` password), creates the tables,
and runs a check. The same steps by hand:

```
python -m pip install -r requirements.txt
psql -U postgres -h localhost -f setup\create_database.sql
python setup\init_db.py
python setup\check_install.py
```

It uses its own database, Redis key prefix (`emgds:`) and port (5050), so it can sit beside other
projects on the same PostgreSQL and Redis.

## 2. Run

```
start.bat
```

opens two windows (`python worker.py` and `python web.py`) and the browser at
<http://127.0.0.1:5050>. Try it with the ZIPs in `sample_data\` (synthetic signals; the video
prints the EMG time and draws the crank, so you can see that everything is in step).

## 3. What goes in a ZIP

Any mix of video (`mp4 mov avi mkv …`), EMG tables, resistance tables (`csv txt tsv`) and other files.
A record is **datetime + subject ID**, written `YYYYMMDD_HHMMSS_ID`. For each file the platform looks,
in this order, at:

0. **data files that name themselves** — `11461129_EMG_20261204.csv`, `11461129_Pedal_20261204.csv`,
   `11461129_Resistance_20261204.csv` (ID, kind, date). The time of day is read from the pedal file's
   clock (`timestamp` − `session_seconds`), other files in the ZIP (`side.MP4`, `front.MP4`) join the
   record, and a manifest is then only used for `emg_fs`, `channels` and `notes`.
1. **`manifest.json`** in the ZIP
   ```json
   { "datetime": "2026-10-13T15:30:00", "subject_id": "P01",
     "video_offset_s": 1.0, "res_offset_s": -0.5, "emg_fs": 2000,
     "channels": ["R VL", "R RF"], "notes": "..." }
   ```
   Only the first two are required. Several records: `{"records": [{..., "folder": "day1"}, ...]}`
   or `"files": {"emg": "a.csv", "resistance": "b.csv", "video": "v.mp4"}` per record.
2. **a folder name** — `20261013_1530_P01/EMG.csv`
3. **the file name** — `20261013_1530_P01_emg.csv`, `P01_20261013_153000_video.mp4`
4. **the upload form** (date-time and subject ID), then the **ZIP's own name** (`P01_20261013_1530.zip`)

One ZIP may hold many records, and the methods can be mixed. If a file still has no record, the job
fails with a message that says which file. Uploading a record again adds or replaces its files and
processes it again. Datetimes are read in the zone set in `config.py` (`Asia/Taipei`).

**What each file is.** Video by extension. Tables by name (`emg`, `trigno`, `delsys` → EMG;
`resistance`, `pedal`, `crank`, `torque`, `power`, `load` → resistance), otherwise by column
headers and sampling rate. If a record has several files of a kind, the largest is processed; all
are kept.

**EMG tables.** Lines above the header are skipped (Delsys / Trigno exports). One shared time column
or one per channel (`X[s]`) both work; with no time column the rate in `config.py` (2000 Hz) is used.
Volts, millivolts or microvolts are recognised from the header, otherwise from the amplitude, and
stored as millivolts.

**Resistance tables.** Columns are matched by name: `Timestamp`/`time`, `Angle`, `crankLeft`,
`CrankRight` (torque), and if present `torque`, `cadence`/`rpm`, `power`/`watt`,
`resistance`/`load`/`level`. Timestamps may be date-times, epoch seconds or milliseconds, or seconds.
Cadence and power are derived from crank angle and torque when the file has none. Other numeric
columns are kept in `extra`.

## 4. The pages

- **Home** — service lights (PostgreSQL, TimescaleDB, Redis, worker, ffmpeg), totals, latest records.
- **Upload** — drop a ZIP; upload and processing progress are shown live.
- **Records** — search by subject, date range, status, kind of data, text.
- **Record › Overview** — files, signal quality per channel, warnings, notes, *Process again*
  (with a sampling-rate override), delete.
- **Record › Viewer** — the video with a progress bar, play/pause, frame steps and speed; under one
  clock run the EMG tracks (RMS envelope or raw signal) and the resistance tracks (torque left/right,
  crank angle, cadence, power). Click or drag on the signals or the whole-record strip to move.
  Video and resistance offsets can be nudged while watching and then saved.
- **Record › Analysis** — per-channel amplitude, bursts, median-frequency trend; RMS and median
  frequency over time; EMG and torque through the pedal cycle (by crank angle); statistics for any
  part of the record.
- **Record › Downloads** — raw files singly or as a ZIP; raw EMG from the database as CSV; every
  result as CSV or JSON; a results ZIP; raw + results in one ZIP; statistics of a chosen part.
- **Jobs** — the queue and its history.
- **SQL** — run queries as the read-only role (examples included), download the result as CSV.

## 5. How time is handled

Time 0 of a record is **EMG sample 0**. `record.video_offset_s` and `record.res_offset_s` say how many
seconds after that the video and the resistance file start (negative = earlier). The viewer plays
`video.currentTime = T − video offset`. There is no automatic alignment: set the offsets in the
manifest or by eye in the viewer.

The sampling rate comes from the EMG file's time column. As a check the worker looks for mains hum:
if it is clearly present but not at 60 Hz, the time column is wrong by that factor, and the Overview
page says which rate is likely. Type it into *Sampling rate override* and process again.

## 6. Crank angle from the video, and automatic synchronisation

When a record has a **side-view video** of the rider, processing measures the crank angle in every
frame and stores it in the table `crank_sample` (also: Viewer track *Crank angle (video)*, download
`crank_angle.csv`, and the EMG-by-crank-angle chart on the Analysis page).

- **Convention.** 0° = pedal straight above the crank centre, 90° = pointing forward, increasing with
  forward pedalling (clockwise seen from the bike's right side). `left_deg = right_deg + 180`.
- **How** (`datastore/crank.py`, `datastore/pose.py`).
  1. A pose model finds every person who stays in view. The rider is the one whose ankles go round;
     bystanders are ignored. Only a square around the rider's feet is read after that.
  2. The crank centre is the centre of the rings that everything turning about the bottom bracket
     leaves in the "how much does each pixel change" image.
  3. The chainring and crank arm turn as one rigid body. A ring-shaped strip around the centre is
     unrolled and matched, frame by frame, against a template of the turning parts. This gives the
     turn of every frame to a fraction of a degree, but from an unknown zero.
  4. The zero comes from the shoe: shifting each frame by minus the pedal's position makes the shoe
     stand still, and only the right pedal direction and crank length give a sharp average.
- **Which video.** A file with `side` in its name is the one measured. `front` (or `font`) and other
  videos are kept, get a browser copy, and are lined up with the side video by their sound tracks.
  The Viewer has a *Camera* box to switch between them.
- **Synchronisation without a sync event** (`datastore/sync.py`). The pedal power meter reports the
  time of every crank turn on its own clock (`crank_revolutions`, `crank_event_time` in the pedal
  file) and marks each turn at the same crank position. There is exactly one shift of the video at
  which the crank is at one and the same angle at every reported turn; that shift places the video.
  The recording program's clock (`session_seconds`, also the EMG clock) is tied to the meter's clock
  by the fastest message. The result, its scatter and a check of the EMG bursts against the crank
  angle are on the Overview page under *Crank angle and synchronisation*.
- **EMG sampling rate.** If the EMG file's time column disagrees with how long the recording lasted
  by the recording program's clock, and the usual rate (2000 Hz, `config.py`) agrees, the usual rate
  is used and the Overview page says so.
- **Needs:** `opencv-python-headless` (in `requirements.txt`), ffmpeg, and the two model files in
  `models/` (BlazePose, from the OpenCV Zoo, Apache-2.0; no PyTorch or MediaPipe). About 1 GB of
  memory and a couple of minutes per two-minute 120 fps video.
- **Limits.** The rider must be seen from the side with the chainring in view; a chain guard that
  hides it, or someone standing in front of it, stops the measurement (the Overview page says why).
  The zero of the angle rests on the shoe and is good to a few degrees. Changing the video offset in
  the Viewer moves the stored crank angle with it.

## 7. Body stability from the front view

When a record has a side video (for the crank angle) **and** a front video (`front` in its name), the
front view is followed too (`datastore/stability.py`) and the result is laid over the crank angle:

- **Signals**, about 30 a second: sideways position of head, shoulders and hips; trunk lean; shoulder
  tilt; each knee sideways from the hips. Positions are in % of the rider's shoulder width (no
  calibration needed), + = rider's right, for a knee + = outwards. Table `body_sample`.
- **Camera movement** is measured on the background beside the rider and taken out first. A
  stabilised or hand-held front camera otherwise looks like the body swaying.
- **Three parts of each signal:** the movement that repeats *with the pedal turn* (a curve over
  0..360°), the *slow shift* (5 s running average), and the *scatter* from turn to turn that is left.
  The scatter is the stability figure: smaller is steadier.
- **Where:** Analysis page, card *Body stability (front view) through the pedal cycle* (table, curves
  by crank angle, range per turn over the record); a line on the Overview page; downloads
  `body_front_view.csv`, `body_stability_summary.csv`, `body_by_crank_angle.csv`, `body_per_turn.csv`.
- **Which person:** the one whose knees rise and fall in step with the crank angle from the side
  view. The same test shows that the two cameras are lined up.
- **Limits:** one camera gives movement in the picture plane only (sideways and up-down, not
  towards the camera). Values are relative to shoulder width, not centimetres.

### Several people in view, and recordings with few turns

- **Side view:** the rider is the person whose ankles go round; which way the rider faces is read
  from the legs only (toes and knees point forward), because a helper standing close behind can
  take over the head and shoulder points.
- **Front view:** the rider is the part of the picture that changes in step with the crank angle
  from the side view. The body points are searched in crops around it; if they cannot be trusted
  the Overview page says so and no stability figures are stored.
- **Overview page:** the card *The rider, as found in the videos* shows both views with the rider
  marked, so a wrong choice is seen at once.
- **Steady, slow pedalling** (few turns, no start-up in the pedal data) cannot be placed by the
  crank turns alone. The platform then uses the crank position at which the power meter marks a
  turn, learned from recordings that were placed beyond doubt (fallback: `METER_MARK_DEG` in
  `config.py`).
- **EMG files with a `clock_epoch_s` column:** the column is not a muscle; it gives the true sample
  rate and when EMG sample 0 was taken relative to the pedal file's clock.

## 8. Compare, and the language switch

- **Compare** (in the top bar, or tick records on the Records page and press *Compare the ticked
  records*): two to eight records side by side. Every measure the records share is listed with
  the difference against the baseline (the first record; *Make this the baseline* changes it):
  length, crank turns, cadence, power and work; per muscle the mean and peak RMS, active share,
  median frequency and its trend, where in the pedal turn the muscle is most active (differences
  the shorter way round the circle) and how sharply; per body part the stability figures. Two
  charts overlay the records through the pedal cycle (EMG of one muscle; one body signal). The
  whole table can be downloaded as CSV. Muscles are matched by channel name.
- **Language** (button at the right of the top bar): Traditional Chinese or English, remembered in
  the browser. A browser that has never used the button starts in Traditional Chinese (`DEFAULT`
  at the top of `static/i18n.js`). The pages are written in English; `static/i18n-zh.js` holds the Chinese for each
  piece of text and `static/i18n.js` swaps it in, also for text that scripts add later. Anything
  without an entry stays in English: processing notes and warnings that carry numbers, file and
  channel names, and CSV column names. To translate more, add a line to `static/i18n-zh.js`.

## 9. Accounts and roles

Nothing is shown without signing in. There are two roles:

| | User | Manager |
|---|---|---|
| Look at records, viewer, analysis, compare, jobs, SQL | yes | yes |
| Download files and results | yes | yes |
| Upload ZIPs, process a record again | no | yes |
| Change notes and offsets, delete records | no | yes |
| Add, change and delete accounts (Users page) | no | yes |

- **First start:** with no accounts in the database every page leads to "Create the first manager".
  That page only works in a browser on the computer that runs the platform (127.0.0.1).
- **Users page** (managers): add an account with a first password, change its role, switch it off
  or on, set a new password, delete it. A manager cannot change the role of, switch off or delete
  their own account, so there is always a manager who can sign in.
- **Your own password:** click your name at the top right.
- **Nobody can sign in any more:** on the computer itself,
  `python tools\manage_user.py password NAME` sets a new password (`list` and `add NAME manager` also exist).
- Passwords are stored salted and hashed in the table `app_user`; the read-only account behind the
  SQL page cannot read that table. Five wrong passwords lock a user name for five minutes. A
  sign-in ends after 12 hours without a request (`EMGDS_SESSION_HOURS`), and at once when the
  password is changed or the account is switched off.
- The cookie is signed with the key in `secret.key` (made on the first start; keep it out of
  shared copies of the folder). The pages are served over plain http: on a network you do not
  control, passwords can be read on the way, so keep it to the lab network or put it behind https.

## 10. Layout

```
web.py            web application (pages, JSON API, downloads)
worker.py         background worker (takes jobs from Redis)
config.py         settings; each can be overridden with an EMGDS_* environment variable
datastore/        naming.py (file -> record), parsers.py (tables), analysis.py (signal processing),
                  pipeline.py (unpack + process), db.py, jobs.py
                  auth.py (accounts, sign-in, who may do what)
                  pose.py, crank.py (crank angle from video), sync.py (clocks),
                  stability.py (body movement in the front view)
models/           the two pose model files
setup/            create_database.sql, schema.sql, init_db.py, check_install.py, setup_windows.bat
templates/ static/   pages, charts.js and viewer.js (no external libraries)
tools/make_sample.py regenerates sample_data/
tools/manage_user.py accounts from the command line (forgotten password)
storage/          uploads/, records/<key>/raw/, records/<key>/derived/
```

Raw EMG is stored one row per sample and channel (about 100 bytes a row with its index), and the
worker compresses each day's chunk after loading: a 5-minute, 14-channel, 2000 Hz recording
(8.4 million rows) takes about 90 MB.

## 11. Limits to know about

- No login. It listens on this PC only; set `EMGDS_HOST=0.0.0.0` to serve the local network, and
  only on a network you trust. The passwords in `setup\create_database.sql` are classroom defaults.
- One worker, one job at a time.
- Without ffmpeg, a video the browser cannot decode (HEVC, some MOV/AVI) will not play; it can
  still be downloaded.
- Burst counts and the median-frequency trend are simple screening measures, not clinical ones.

## 8. Muscle report (Analysis page)

On a record's **Analysis** page, *Generate the report* queues a job (kind `report`, `datastore/report.py`) that
compares every EMG channel with normal pedalling values and writes a PDF:

- **What it needs**: the EMG file and a crank angle (`crank_sample`, from the side-view video). The muscle is read
  from the channel name (vastus medialis / VM, vastus lateralis / VL, rectus femoris / RF, soleus / SOL,
  gastrocnemius / GAS, tibialis anterior / TA, biceps femoris / BF, gluteus maximus / GMAX; side from R/L or 右/左).
- **Sync**: the stored video offset is refined by the *push* method — a weak rider's crank speed surges after
  every push, so the knee-extensor EMG bursts must line up with the cadence ripple measured in the video
  (start-up included, which removes the one-turn ambiguity); the speed peak lags the EMG peak by about 1/8 turn
  + 0.08 s, and of the two half-turn candidates the one that puts the knee extensors in the downstroke is taken.
  The power meter's turn events are *not* used for this (a trainer's virtual turn count is not tied to a crank
  position). Absolute angles are good to about ±30°; timing between muscles and amplitudes do not depend on it.
- **Normal values**: healthy adults at moderate load (Hug & Dorel 2009 and others): % of own peak at 8 crank
  angles and typical peak / resting multiples (VM/VL 20×, RF 14×, GAS 16×, SOL 10×, TA 6×).
- **Scores, all −10…+10**: by phase (push early 0–90°, push late 90–180°, recovery early 180–270°, recovery late
  270–360°) `S_dist` = share of the muscle's activity in the phase minus the normal share (2.5 points = 1) and
  `S_int` = log2 of phase RMS/rest over the normal multiple (4× = ±10); per muscle `S_amp` (peak/rest vs normal
  peak multiple) and `S_timing` (activity centre vs normal centre, 9° = 1 point, negative = late). A resting
  baseline above 30 µV marks a noisy channel: its amplitude scores are not given.
- **Body stability (side view)**: BlazePose on the side proxy video (head, shoulders, hips), in % of trunk length,
  split into the movement repeating with the turn, a 5 s slow shift and the turn-to-turn scatter. The picture
  behind the rider is masked (a helper standing close behind otherwise takes over the head and shoulders).
- **Output**: `derived/report/` (report.pdf, report.json, polar.png, stability.png), the result
  `muscle_report` (Analysis page, `/records/<key>/report`, Downloads as `muscle_report*.*`, and in the result ZIPs).
  The PDF embeds Microsoft JhengHei when present, else `fonts/NotoSansCJKtc-Regular-subset.ttf` (bundled).
- Needs `matplotlib` and `reportlab` (in `requirements.txt`).
