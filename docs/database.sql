CREATE EXTENSION IF NOT EXISTS timescaledb;
CREATE EXTENSION IF NOT EXISTS pgcrypto;

DO $$ BEGIN
    CREATE TYPE session_state AS ENUM ('created', 'uploading', 'ingesting', 'validated', 'ready', 'failed');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TYPE source_kind AS ENUM ('emg', 'pedal', 'trainer', 'angle', 'meta', 'video1', 'video2');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
-- 既有資料庫升級：為兩台攝影機各保留一種來源類型（video1／video2）。
ALTER TYPE source_kind ADD VALUE IF NOT EXISTS 'video1';
ALTER TYPE source_kind ADD VALUE IF NOT EXISTS 'video2';
DO $$ BEGIN
    CREATE TYPE job_state AS ENUM ('queued', 'leased', 'done', 'failed', 'dead');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;
DO $$ BEGIN
    CREATE TYPE alert_status AS ENUM ('green', 'yellow', 'red', 'unknown');
EXCEPTION WHEN duplicate_object THEN NULL; END $$;

-- 受測者基本資料（身高：cm；體重：kg；可為 NULL）
CREATE TABLE IF NOT EXISTS patient (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    patient_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    sex TEXT NOT NULL DEFAULT '未指定',
    notes TEXT NOT NULL DEFAULT '',
    height_cm NUMERIC(5,2) CHECK (height_cm > 0),
    weight_kg NUMERIC(5,2) CHECK (weight_kg > 0)
);

-- 每次量測與騎乘紀錄
CREATE TABLE IF NOT EXISTS session (
    session_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    capture_id TEXT NOT NULL UNIQUE,
    patient_id TEXT NOT NULL REFERENCES patient(patient_id) ON UPDATE CASCADE,
    state session_state NOT NULL DEFAULT 'created',
    action_type TEXT,
    started_at TIMESTAMPTZ,
    test_time_sec INTEGER,
    resistance_lvl NUMERIC(10,2),
    has_baseline BOOLEAN NOT NULL DEFAULT FALSE,
    sample_rate_hz INTEGER,
    mapping_name TEXT,
    filter_version TEXT,
    parser_version TEXT,
    avg_power_w DOUBLE PRECISION,
    max_power_w DOUBLE PRECISION,
    avg_cadence_rpm DOUBLE PRECISION,
    total_distance_km DOUBLE PRECISION,
    avg_left_balance_pct NUMERIC(10,2),
    avg_right_balance_pct NUMERIC(10,2),
    notes TEXT DEFAULT '',
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    ready_at TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS ix_session_patient ON session(patient_id, created_at DESC);
CREATE INDEX IF NOT EXISTS ix_session_state ON session(state);

-- EMG 通道與肌肉對照
CREATE TABLE IF NOT EXISTS session_channel (
    session_id BIGINT NOT NULL REFERENCES session(session_id) ON DELETE CASCADE,
    channel_no SMALLINT NOT NULL CHECK (channel_no BETWEEN 0 AND 15),
    muscle_label TEXT NOT NULL,
    sensor_serial TEXT,
    PRIMARY KEY (session_id, channel_no)
);

-- 基線與警示門檻
CREATE TABLE IF NOT EXISTS session_baseline (
    baseline_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id BIGINT NOT NULL REFERENCES session(session_id) ON DELETE CASCADE,
    channel_no SMALLINT NOT NULL CHECK (channel_no BETWEEN 0 AND 15),
    action_type TEXT NOT NULL,
    base_rms_mv DOUBLE PRECISION,
    yellow_dev_pct NUMERIC(8,2),
    red_dev_pct NUMERIC(8,2),
    quality TEXT,
    method TEXT,
    source_path TEXT,
    reason TEXT,
    mapping_name TEXT,
    sensor_serial TEXT,
    sample_rate_hz INTEGER,
    filter_version TEXT,
    base_time_sec SMALLINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, channel_no, action_type)
);

-- 上傳的原始檔案資訊
CREATE TABLE IF NOT EXISTS source_file (
    source_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id BIGINT NOT NULL REFERENCES session(session_id) ON DELETE CASCADE,
    kind source_kind NOT NULL,
    original_filename TEXT,
    sha256 CHAR(64) NOT NULL,
    rel_path TEXT NOT NULL,
    byte_size BIGINT,
    row_count BIGINT,
    revision INTEGER NOT NULL DEFAULT 1,
    is_current BOOLEAN NOT NULL DEFAULT TRUE,
    uploaded_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (session_id, kind, revision),
    UNIQUE (session_id, kind, sha256)
);

-- 檔案入庫工作佇列
CREATE TABLE IF NOT EXISTS ingest_job (
    job_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    session_id BIGINT NOT NULL REFERENCES session(session_id) ON DELETE CASCADE,
    fingerprint TEXT NOT NULL UNIQUE,
    state job_state NOT NULL DEFAULT 'queued',
    attempts INTEGER NOT NULL DEFAULT 0,
    max_attempts INTEGER NOT NULL DEFAULT 5,
    leased_by TEXT,
    lease_until TIMESTAMPTZ,
    last_error TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS ix_job_claimable ON ingest_job(state, lease_until)
    WHERE state IN ('queued', 'leased');

-- 原始 EMG 波形
CREATE TABLE IF NOT EXISTS emg_sample (
    ts TIMESTAMPTZ NOT NULL,
    session_id BIGINT NOT NULL,
    channel_no SMALLINT NOT NULL,
    emg_value_mv REAL NOT NULL
);
SELECT create_hypertable('emg_sample', 'ts', chunk_time_interval => INTERVAL '1 day', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS ix_emg_sample_sess ON emg_sample(session_id, channel_no, ts);

-- 濾波後的 EMG RMS 特徵
CREATE TABLE IF NOT EXISTS emg_feature (
    bucket_start TIMESTAMPTZ NOT NULL,
    session_id BIGINT NOT NULL,
    channel_no SMALLINT NOT NULL,
    rms_mv DOUBLE PRECISION,
    max_rms_mv DOUBLE PRECISION,
    base_rms_mv DOUBLE PRECISION,
    deviation_pct NUMERIC(10,2),
    alert alert_status NOT NULL DEFAULT 'unknown',
    quality TEXT,
    PRIMARY KEY (session_id, channel_no, bucket_start)
);
SELECT create_hypertable('emg_feature', 'bucket_start', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);

-- 踏板取樣資料
CREATE TABLE IF NOT EXISTS pedal_sample (
    ts TIMESTAMPTZ NOT NULL,
    session_id BIGINT NOT NULL,
    total_power_w DOUBLE PRECISION,
    left_power_w DOUBLE PRECISION,
    right_power_w DOUBLE PRECISION,
    left_balance_pct NUMERIC(10,2),
    right_balance_pct NUMERIC(10,2),
    cadence_rpm DOUBLE PRECISION,
    crank_revolutions BIGINT,
    crank_event_time DOUBLE PRECISION,
    left_pedal_deg DOUBLE PRECISION,
    right_pedal_deg DOUBLE PRECISION,
    pedaling BOOLEAN,
    quality TEXT
);
SELECT create_hypertable('pedal_sample', 'ts', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS ix_pedal_sess ON pedal_sample(session_id, ts);

-- 訓練台取樣資料
CREATE TABLE IF NOT EXISTS trainer_sample (
    ts TIMESTAMPTZ NOT NULL,
    session_id BIGINT NOT NULL,
    distance_km DOUBLE PRECISION,
    speed_kmh DOUBLE PRECISION,
    power_w DOUBLE PRECISION,
    cadence_rpm DOUBLE PRECISION,
    resistance_level DOUBLE PRECISION,
    resistance_native_commanded DOUBLE PRECISION,
    resistance_native_reported DOUBLE PRECISION,
    heart_rate_bpm DOUBLE PRECISION,
    energy_kcal DOUBLE PRECISION,
    quality TEXT
);
SELECT create_hypertable('trainer_sample', 'ts', chunk_time_interval => INTERVAL '7 days', if_not_exists => TRUE);
CREATE INDEX IF NOT EXISTS ix_trainer_sess ON trainer_sample(session_id, ts);

-- EMG 每秒彙總檢視
CREATE MATERIALIZED VIEW IF NOT EXISTS emg_feature_1s
WITH (timescaledb.continuous) AS
SELECT session_id, channel_no, time_bucket(INTERVAL '1 second', bucket_start) AS sec,
       avg(rms_mv) AS avg_rms_mv, max(max_rms_mv) AS max_rms_mv
FROM emg_feature
GROUP BY session_id, channel_no, sec
WITH NO DATA;
SELECT add_continuous_aggregate_policy('emg_feature_1s',
    start_offset => NULL, end_offset => NULL,
    schedule_interval => INTERVAL '1 hour', if_not_exists => TRUE);

ALTER TABLE emg_sample SET (
    timescaledb.compress,
    timescaledb.compress_segmentby = 'session_id, channel_no',
    timescaledb.compress_orderby = 'ts'
);
SELECT add_compression_policy('emg_sample', INTERVAL '7 days', if_not_exists => TRUE);

-- 網頁使用者、角色及 API 金鑰
-- api_token 為驗證用 SHA-256 雜湊；api_token_encrypted 保存可複製的加密金鑰。
-- 加密密碼來自 API_TOKEN_ENCRYPTION_KEY，未設定時使用 WEB_SECRET_KEY。
CREATE TABLE IF NOT EXISTS app_user (
    user_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    display_name TEXT,
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('admin', 'user')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_login_at TIMESTAMPTZ,
    token_created_at TIMESTAMPTZ,
    token_last_used_at TIMESTAMPTZ,
    api_token TEXT,
    api_token_suffix VARCHAR(5),
    api_token_encrypted BYTEA
);
CREATE UNIQUE INDEX IF NOT EXISTS ux_app_user_api_token ON app_user(api_token);

-- 手機 App 登入憑證：每次登入一筆，與收集端的裝置金鑰（app_user.api_token）分開，登出只作廢該筆
CREATE TABLE IF NOT EXISTS mobile_session (
    mobile_session_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES app_user(user_id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    device_name TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_used_at TIMESTAMPTZ,
    expires_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_mobile_session_user ON mobile_session(user_id);

-- 系統操作稽核紀錄
CREATE TABLE IF NOT EXISTS audit_log (
    audit_id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    at TIMESTAMPTZ NOT NULL DEFAULT now(),
    actor TEXT,
    action TEXT NOT NULL,
    target TEXT,
    detail TEXT,
    ip TEXT
);
CREATE INDEX IF NOT EXISTS ix_audit_at ON audit_log(at DESC);
