-- Applied by  python setup/init_db.py  (safe to run again).

CREATE TABLE IF NOT EXISTS subject (
    subject_id  text PRIMARY KEY,
    name        text,
    notes       text,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS upload (
    id           bigserial PRIMARY KEY,
    filename     text NOT NULL,
    size_bytes   bigint,
    sha256       text,
    stored_path  text,
    form_datetime text,
    form_subject  text,
    notes        text,
    uploaded_at  timestamptz NOT NULL DEFAULT now()
);

-- One record = one recording session = datetime + subject id.
CREATE TABLE IF NOT EXISTS record (
    id             bigserial PRIMARY KEY,
    record_key     text NOT NULL UNIQUE,            -- YYYYMMDD_HHMMSS_SUBJECT
    subject_id     text NOT NULL REFERENCES subject,
    recorded_at    timestamptz NOT NULL,
    upload_id      bigint REFERENCES upload ON DELETE SET NULL,
    key_source     text,                            -- manifest | folder | filename | form | zipname
    status         text NOT NULL DEFAULT 'new',     -- new | processing | ready | failed
    notes          text,
    duration_s     double precision,
    emg_fs         double precision,                -- sampling rate in use
    emg_fs_file    double precision,                -- rate implied by the file's time column
    emg_fs_override double precision,               -- set by the user; wins over the file
    emg_channels   integer,
    video_offset_s double precision NOT NULL DEFAULT 0,  -- video time 0 = this many s after EMG sample 0
    res_offset_s   double precision NOT NULL DEFAULT 0,  -- resistance row 0 = this many s after EMG sample 0
    created_at     timestamptz NOT NULL DEFAULT now(),
    processed_at   timestamptz,
    UNIQUE (subject_id, recorded_at)
);
CREATE INDEX IF NOT EXISTS record_time_idx ON record (recorded_at DESC);

CREATE TABLE IF NOT EXISTS record_file (
    id          bigserial PRIMARY KEY,
    record_id   bigint NOT NULL REFERENCES record ON DELETE CASCADE,
    kind        text NOT NULL,          -- video | emg | resistance | other | proxy
    is_primary  boolean NOT NULL DEFAULT false,
    name        text NOT NULL,          -- file name inside the record
    rel_path    text NOT NULL,          -- path below the storage folder
    size_bytes  bigint,
    sha256      text,
    meta        jsonb NOT NULL DEFAULT '{}',
    added_at    timestamptz NOT NULL DEFAULT now(),
    UNIQUE (record_id, name)
);

CREATE TABLE IF NOT EXISTS job (
    id          text PRIMARY KEY,
    kind        text NOT NULL,          -- ingest | process | report
    upload_id   bigint REFERENCES upload ON DELETE SET NULL,
    record_id   bigint REFERENCES record ON DELETE CASCADE,
    params      jsonb NOT NULL DEFAULT '{}',
    status      text NOT NULL DEFAULT 'queued',   -- queued | running | done | failed
    progress    real NOT NULL DEFAULT 0,
    message     text,
    error       text,
    created_at  timestamptz NOT NULL DEFAULT now(),
    started_at  timestamptz,
    finished_at timestamptz
);
CREATE INDEX IF NOT EXISTS job_created_idx ON job (created_at DESC);

CREATE TABLE IF NOT EXISTS emg_channel (
    record_id  bigint NOT NULL REFERENCES record ON DELETE CASCADE,
    channel    smallint NOT NULL,
    name       text NOT NULL,
    PRIMARY KEY (record_id, channel)
);

-- Named JSON results: quality, emg_summary, resistance_summary, crank_profile ...
CREATE TABLE IF NOT EXISTS record_result (
    record_id  bigint NOT NULL REFERENCES record ON DELETE CASCADE,
    name       text NOT NULL,
    data       jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (record_id, name)
);

-- ---- time series (TimescaleDB hypertables) ---------------------------------
-- "time" = record.recorded_at + t_s ;  EMG t_s = seconds since EMG sample 0.

CREATE TABLE IF NOT EXISTS emg_sample (
    "time"     timestamptz NOT NULL,
    record_id  integer NOT NULL,
    channel    smallint NOT NULL,
    t_s        double precision NOT NULL,
    mv         real NOT NULL                 -- millivolts
);
SELECT create_hypertable('emg_sample', 'time', chunk_time_interval => interval '1 day',
                         create_default_indexes => false, if_not_exists => true);
CREATE INDEX IF NOT EXISTS emg_sample_rec_idx ON emg_sample (record_id, channel, "time");

CREATE TABLE IF NOT EXISTS emg_feature (
    "time"     timestamptz NOT NULL,
    record_id  integer NOT NULL,
    channel    smallint NOT NULL,
    t_s        double precision NOT NULL,    -- centre of the window
    rms        real,                         -- mV, band-passed 20-450 Hz
    mav        real,                         -- mV
    mdf        real,                         -- median frequency, Hz
    mnf        real                          -- mean frequency, Hz
);
SELECT create_hypertable('emg_feature', 'time', chunk_time_interval => interval '7 days', if_not_exists => true);
CREATE INDEX IF NOT EXISTS emg_feature_rec_idx ON emg_feature (record_id, channel, "time");

CREATE TABLE IF NOT EXISTS resistance_sample (
    "time"       timestamptz NOT NULL,
    record_id    integer NOT NULL,
    t_s          double precision NOT NULL,  -- seconds since the file's first row; add record.res_offset_s to line up with EMG
    angle_deg    real,                       -- crank angle 0-360
    torque_left  real,                       -- N·m
    torque_right real,
    torque_total real,
    cadence_rpm  real,
    power_w      real,
    resistance   real,                       -- resistance / load level if the file has one
    extra        jsonb                       -- any other numeric column
);
SELECT create_hypertable('resistance_sample', 'time', chunk_time_interval => interval '7 days', if_not_exists => true);
CREATE INDEX IF NOT EXISTS resistance_rec_idx ON resistance_sample (record_id, "time");

-- Crank angle measured in the side-view video, one row per video frame.
-- t_s is on the record's clock (seconds since EMG sample 0), so it lines up with emg_sample and emg_feature as it is.
CREATE TABLE IF NOT EXISTS crank_sample (
    "time"       timestamptz NOT NULL,
    record_id    integer NOT NULL,
    t_s          double precision NOT NULL,
    right_deg    real NOT NULL,              -- right crank: 0 = pedal at the top, 90 = pointing forward (clockwise seen from the right)
    left_deg     real NOT NULL,              -- left crank = right + 180
    turn         integer NOT NULL,           -- whole turns of the right crank since the video began
    cadence_rpm  real
);
SELECT create_hypertable('crank_sample', 'time', chunk_time_interval => interval '7 days', if_not_exists => true);
CREATE INDEX IF NOT EXISTS crank_rec_idx ON crank_sample (record_id, "time");

-- Body movement seen in the front-view video, about 30 rows a second, with the crank angle from the side view.
-- Sideways positions in percent of the rider's shoulder width, each about its own average (+ = rider's right;
-- for a knee + = outwards, relative to the middle of the hips); angles in degrees. Camera movement is taken out.
CREATE TABLE IF NOT EXISTS body_sample (
    "time"            timestamptz NOT NULL,
    record_id         integer NOT NULL,
    t_s               double precision NOT NULL,   -- record clock (seconds since EMG sample 0)
    right_deg         real NOT NULL,               -- right crank angle at that moment (side view)
    head_pct          real,
    shoulders_pct     real,
    hips_pct          real,
    trunk_lean_deg    real,
    shoulder_tilt_deg real,
    knee_right_pct    real,
    knee_left_pct     real
);
SELECT create_hypertable('body_sample', 'time', chunk_time_interval => interval '7 days', if_not_exists => true);
CREATE INDEX IF NOT EXISTS body_rec_idx ON body_sample (record_id, "time");

-- Compression for raw EMG (TimescaleDB Community edition; skipped on the Apache edition).
-- Raw EMG is about 100 bytes a row with its index; compressed it is a small fraction of that.
-- The worker compresses a record's chunk right after loading it (datastore/pipeline.py).
DO $$ BEGIN
    ALTER TABLE emg_sample SET (timescaledb.compress,
        timescaledb.compress_segmentby = 'record_id, channel',
        timescaledb.compress_orderby = '"time"');
EXCEPTION WHEN OTHERS THEN
    RAISE NOTICE 'compression not enabled: %', SQLERRM;
END $$;

-- A view that is handy on the SQL page.
CREATE OR REPLACE VIEW record_overview AS
SELECT r.record_key, r.subject_id, r.recorded_at, r.status, r.duration_s, r.emg_fs, r.emg_channels,
       (SELECT count(*) FROM record_file f WHERE f.record_id = r.id AND f.kind <> 'proxy') AS files,
       EXISTS (SELECT 1 FROM record_file f WHERE f.record_id = r.id AND f.kind = 'video') AS has_video,
       EXISTS (SELECT 1 FROM record_file f WHERE f.record_id = r.id AND f.kind = 'emg') AS has_emg,
       EXISTS (SELECT 1 FROM record_file f WHERE f.record_id = r.id AND f.kind = 'resistance') AS has_resistance,
       r.id AS record_id
FROM record r;

GRANT SELECT ON ALL TABLES IN SCHEMA public TO emg_ro;

-- Accounts for the web pages (see datastore/auth.py). role: 'manager' or 'user'.
-- The read-only account behind the SQL page is not allowed to read this table.
CREATE TABLE IF NOT EXISTS app_user (
    id            serial PRIMARY KEY,
    username      text NOT NULL UNIQUE,
    full_name     text NOT NULL DEFAULT '',
    role          text NOT NULL CHECK (role IN ('manager', 'user')),
    password_hash text NOT NULL,
    active        boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_login    timestamptz
);
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'emg_ro') THEN
    REVOKE ALL ON app_user FROM emg_ro;
  END IF;
END $$;
