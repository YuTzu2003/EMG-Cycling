"""原始 EMG CSV 入庫到 PostgreSQL + TimescaleDB（Model B）。

流程：讀原始 CSV → COPY 原始波形進 ``emg_sample`` → 沿用現有濾波 / RMS 核心
算 200ms 臨床 RMS → COPY 進 ``emg_feature`` → 建 ``source_file`` → 交易內校驗列數
→ ``session`` 轉 ``ready``。全程單一交易，失敗自動回滾。

★ 單位慣例（對應 schema 註解 E1）★
原始 CSV 的值視為「伏特」。``emg_sample.value_mv`` 存 ``伏特 × 1000``（毫伏）；
``emg_feature.rms_mv`` 直接沿用 ``RMSFeatureExtractor``（內部已 × 1000），與現有
``import_emg_csv`` 產生的數值一致。日後若要從 ``emg_sample`` 重算特徵，需先 ÷1000
還原成伏特再濾波。
"""
from __future__ import annotations

import hashlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

from modules.blueprints.analysis.emg.baseline import (
    EMGPreprocessor,
    FilterSettings,
    RMSFeatureExtractor,
    load_raw_emg_csv,
)
from modules.services import pg

PARSER_VERSION = "pg_ingest.v1"
RMS_WINDOW_SECONDS = 0.2


def _filter_version(settings: FilterSettings) -> str:
    """由實際濾波參數確定性推出版本字串（Codex 審查：版本要能對應參數）。"""
    parts = [f"hp{settings.highpass_hz:g}", f"lp{settings.lowpass_hz:g}"]
    if settings.notch_hz:
        parts.append(f"notch{settings.notch_hz:g}")
    parts.append(f"rms{int(RMS_WINDOW_SECONDS * 1000)}ms")
    return "biquad_" + "_".join(parts)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for chunk in iter(lambda: source.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ingest_emg_csv(
    csv_path: str | Path,
    *,
    patient_code: str,
    patient_name: str | None = None,
    action_type: str = "ride",
    capture_id: str | None = None,
    started_at: datetime | None = None,
    settings: FilterSettings | None = None,
) -> dict:
    """把一份原始 EMG CSV 入庫，回傳摘要 dict。

    通道對應：以 CSV 欄位順序作為 ``channel_no`` 0..N-1，欄名作為肌肉名稱與標籤
    （正式系統改由上傳 manifest 提供對照）。
    """
    csv_path = Path(csv_path)
    if not csv_path.is_file():
        raise FileNotFoundError(csv_path)
    settings = settings or FilterSettings()

    sha = _sha256(csv_path)
    byte_size = csv_path.stat().st_size
    times, columns, sample_rate = load_raw_emg_csv(csv_path, limit_seconds=None)
    channel_names = list(columns.keys())
    n_samples = int(len(times))
    n_channels = len(channel_names)
    if n_channels == 0:
        raise ValueError("CSV 沒有 EMG 通道。")

    capture_id = capture_id or f"{patient_code}-{sha[:12]}"
    started_at = started_at or datetime.now(timezone.utc)
    frames = np.column_stack([columns[name] for name in channel_names]).astype(np.float64)  # volts
    duration_s = float(times[-1] - times[0]) if n_samples else 0.0
    # 每筆樣本的絕對時間（以 started_at 錨定）
    sample_ts = [started_at + timedelta(seconds=float(t)) for t in times]

    with pg.transaction() as conn:
        with conn.cursor() as cur:
            # 冪等 / 恢復（Codex 審查）：
            #  - 已 ready：核對內容 sha256，相符才短路，不符則拒絕（不暗中覆蓋）。
            #  - 非 ready（失敗殘留）：清掉後重做。
            cur.execute("SELECT session_id, state FROM session WHERE capture_id = %s", (capture_id,))
            existing = cur.fetchone()
            if existing:
                existing_id, existing_state = existing
                if existing_state == "ready":
                    cur.execute(
                        "SELECT 1 FROM source_file WHERE session_id = %s AND kind='emg' AND sha256 = %s",
                        (existing_id, sha),
                    )
                    if cur.fetchone():
                        return {"status": "exists", "session_id": existing_id, "capture_id": capture_id}
                    raise RuntimeError("capture_id 已存在但內容不同（sha256 不符），拒絕覆蓋。")
                # 失敗殘留：清掉 hypertable 資料與 session（FK cascade 清關聯表）後重做
                for table in ("emg_sample", "emg_feature", "pedal_sample", "trainer_sample"):
                    cur.execute(f"DELETE FROM {table} WHERE session_id = %s", (existing_id,))
                cur.execute("DELETE FROM session WHERE session_id = %s", (existing_id,))

            # 病人：既有則只取 id、不覆蓋姓名（Codex 審查）
            cur.execute(
                """INSERT INTO patient (patient_id, name) VALUES (%s, %s)
                   ON CONFLICT (patient_id) DO UPDATE SET name = patient.name
                   RETURNING patient_id""",
                (patient_code, patient_name or patient_code),
            )
            patient_id = cur.fetchone()[0]

            # session（ingesting）
            cur.execute(
                """INSERT INTO session
                     (capture_id, patient_id, state, action_type, started_at,
                      test_time_sec, sample_rate_hz, mapping_name, filter_version, parser_version)
                   VALUES (%s,%s,'ingesting',%s,%s,%s,%s,%s,%s,%s)
                   RETURNING session_id""",
                (capture_id, patient_id, action_type, started_at,
                 int(round(duration_s)), int(round(sample_rate)),
                 "csv-column-order", _filter_version(settings), PARSER_VERSION),
            )
            session_id = cur.fetchone()[0]

            # 通道↔肌肉
            for channel_no, name in enumerate(channel_names):
                cur.execute(
                    """INSERT INTO session_channel (session_id, channel_no, muscle_label, sensor_serial)
                       VALUES (%s,%s,%s,%s)""",
                    (session_id, channel_no, name, "imported-csv"),
                )

            # COPY 原始波形 → emg_sample（value_mv = 伏特 × 1000）
            with cur.copy("COPY emg_sample (ts, session_id, channel_no, emg_value_mv) FROM STDIN") as copy:
                for i in range(n_samples):
                    ts = sample_ts[i]
                    row = frames[i]
                    for channel_no in range(n_channels):
                        copy.write_row((ts, session_id, channel_no, float(row[channel_no] * 1000.0)))

            # 濾波 + 200ms RMS（沿用 import_emg_csv 的核心，數值一致）→ emg_feature
            preprocessor = EMGPreprocessor(n_channels, sample_rate, settings)
            extractor = RMSFeatureExtractor(n_channels, sample_rate, window_seconds=RMS_WINDOW_SECONDS)
            batch = max(1, round(sample_rate * RMS_WINDOW_SECONDS))
            feature_count = 0
            # max_rms_mv 與 rms_mv 一致（RMSFeatureExtractor 每個 200ms 視窗只產一個值），
            # 與網站上傳路徑相同，否則 emg_feature_1s 連續聚合的 max 欄位會全是 NULL。
            with cur.copy(
                "COPY emg_feature (bucket_start, session_id, channel_no, rms_mv, max_rms_mv) FROM STDIN"
            ) as copy:
                for start in range(0, n_samples, batch):
                    end = min(n_samples, start + batch)
                    rms_values = extractor.add(preprocessor.process(frames[start:end]))
                    bucket_start = started_at + timedelta(seconds=float(times[end - 1]))
                    for channel_no in range(n_channels):
                        value = rms_values.get(channel_no)
                        if value is None:
                            continue
                        copy.write_row((bucket_start, session_id, channel_no,
                                        float(value), float(value)))
                        feature_count += 1

            # 上傳檔記錄
            cur.execute(
                """INSERT INTO source_file
                     (session_id, kind, original_filename, sha256, rel_path, byte_size, row_count)
                   VALUES (%s,'emg',%s,%s,%s,%s,%s)""",
                (session_id, csv_path.name, sha, csv_path.name, byte_size, n_samples),
            )

            # 交易內校驗（Codex 審查：原始列數 + 特徵列數都要核對）
            cur.execute("SELECT count(*) FROM emg_sample WHERE session_id = %s", (session_id,))
            raw_rows = cur.fetchone()[0]
            expected = n_samples * n_channels
            if raw_rows != expected:
                raise RuntimeError(f"原始列數不符：預期 {expected}，實得 {raw_rows}")
            cur.execute("SELECT count(*) FROM emg_feature WHERE session_id = %s", (session_id,))
            feat_rows = cur.fetchone()[0]
            if feat_rows != feature_count:
                raise RuntimeError(f"特徵列數不符：預期 {feature_count}，實得 {feat_rows}")

            # 轉 ready
            cur.execute(
                "UPDATE session SET state='ready', ready_at=now() WHERE session_id = %s",
                (session_id,),
            )

    return {
        "status": "ready",
        "session_id": session_id,
        "capture_id": capture_id,
        "patient_code": patient_code,
        "channels": n_channels,
        "samples": n_samples,
        "raw_rows": expected,
        "feature_rows": feature_count,
        "sample_rate_hz": round(sample_rate, 2),
        "duration_s": round(duration_s, 2),
    }
