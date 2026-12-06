"""Session 持久化介面（PostgreSQL + TimescaleDB 版）。

★ 本檔已從 SQL Server 遷移到 PostgreSQL + TimescaleDB（Model B）。★
對外 API 不變（save / replace / list_files / get_file / delete / load_session /
list_sessions），所以既有分析、報表與路由不需改動；底層改讀寫新 schema：

- Sessions           → session（外部識別碼沿用字串 capture_id，網站上傳用 TEST-<uuid>）
- EMGData(逐秒)      → emg_feature（200ms 臨床 RMS，直接存上傳時已算好的特徵點）
- PedalData          → pedal_sample
- TrainerData        → trainer_sample
- TestBaselines      → session_baseline
- SourceFiles        → source_file（原始檔仍存磁碟 data/sessions/<test_id>/）

注意：網站上傳路徑把「原始波形」存在磁碟（可由既有原始檔下載取回），特徵存 emg_feature；
TimescaleDB 的 emg_sample（整段原始波形入庫）由 manage.py ingest-emg / 伺服器 worker
負責。兩者皆為有效來源。
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from werkzeug.utils import secure_filename

from modules.services import pg
from modules.services.analysis_cache import invalidate as invalidate_analysis_cache
from modules.services.analysis_cache import session_directory

ROOT = Path(__file__).resolve().parents[2]

_ALERT_MAP = {
    "green": "green", "normal": "green", "正常": "green",
    "yellow": "yellow", "warning": "yellow", "注意": "yellow",
    "red": "red", "focus": "red", "alert": "red", "異常": "red",
}


def _number(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _int(value):
    number = _number(value)
    return None if number is None else int(number)


def _bool(value):
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return None
    return str(value).strip().casefold() in {"1", "true", "yes", "y", "t"}


def _muscle_key(value) -> str:
    """讓不同來源的肌肉標籤可以互相比對（沿用舊行為）。"""
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _filter_signature(filter_settings) -> str | None:
    """把濾波設定正規化成字串存 session.filter_version。

    兩次測試比較只需要「設定是否相同」，所以存可確定重建的簽章即可
    （session_compare 以相等性判斷）。
    """
    if not isinstance(filter_settings, dict) or not filter_settings:
        return None
    return json.dumps(filter_settings, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _alert(value) -> str:
    return _ALERT_MAP.get(str(value or "").strip().casefold(), "unknown")


def _started_at(session: dict) -> datetime:
    """文件 started_at（ISO 字串）→ aware UTC datetime。"""
    try:
        value = datetime.fromisoformat(str(session.get("started_at", "")).replace("Z", "+00:00"))
    except ValueError:
        value = datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _source_root() -> Path:
    # One folder per test under data/sessions/<test_id>/: raw CSVs sit at the
    # top, with videos/ and cache/ subfolders beside them.
    path = ROOT / "data" / "sessions"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _mean(rows: list[dict], field: str):
    values = [v for row in rows if (v := _number(row.get(field))) is not None]
    return sum(values) / len(values) if values else None


def _duration(session: dict) -> int | None:
    values = [_number(row.get("time_s")) for stream in ("emg", "pedal", "trainer")
              for row in session.get(stream, [])]
    values = [v for v in values if v is not None]
    return int(max(values)) if values else None


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _session_pk(cur, capture_id: str):
    cur.execute("SELECT session_id FROM session WHERE capture_id = %s", (capture_id,))
    row = cur.fetchone()
    return row[0] if row else None


def _purge_session(cur, session_id: int) -> None:
    """刪一個 session 的全部資料（hypertable 無 FK，需手動刪；關聯表靠 FK cascade）。"""
    for table in ("emg_sample", "emg_feature", "pedal_sample", "trainer_sample"):
        cur.execute(f"DELETE FROM {table} WHERE session_id = %s", (session_id,))
    cur.execute("DELETE FROM session WHERE session_id = %s", (session_id,))


# --------------------------------------------------------------------------- #
# 寫入
# --------------------------------------------------------------------------- #
def save(session: dict, files: dict[str, tuple[str, bytes]], *, source: str = "upload",
         test_id: str | None = None, capture_id: str | None = None,
         action_type: str | None = None) -> str:
    """儲存一次測試。

    ``test_id`` 代表「替換既有測試」（必須已存在）；``capture_id`` 則是由收集端
    提供的新識別碼（Qt 上傳用），不帶替換語意。兩者都沒給就自動產生。
    ``action_type`` 是臨床動作類型（如「固定阻力騎乘」／「EMG 20 秒基準」）；
    收集端有帶就存它，否則退回 ``source``（清單頁的「試驗項目」欄）。
    """
    patient_code = str((session.get("subject") or {}).get("patientId") or "").strip()
    if not patient_code:
        raise ValueError("A patient ID is required.")
    replacing = test_id is not None
    test_id = test_id or capture_id or f"TEST-{uuid4()}"
    started_at = _started_at(session)
    root = _source_root().resolve()
    target_folder = (root / test_id).resolve()
    # test_id 可能來自收集端（capture_id），不可以讓它跳出受控目錄
    if target_folder.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    if replacing:
        invalidate_analysis_cache(test_id)
    # 一律先寫到暫存目錄再原子換上：中途失敗不會留下半套目錄，重傳也不會撞名
    folder = root / f".staging-{uuid4()}"
    folder.mkdir()
    saved: dict[str, tuple[Path, str, int]] = {}  # kind -> (path, sha256, size)
    try:
        for kind, (filename, content) in files.items():
            path = folder / (secure_filename(filename) or f"{kind}.csv")
            path.write_bytes(content)
            saved[kind] = (path, _sha256_bytes(content), len(content))

        pedal = session.get("pedal", [])
        trainer = session.get("trainer", [])
        left_balance = _mean(pedal, "left_balance_percent")
        distances = [v for row in trainer if (v := _number(row.get("session_distance_meters"))) is not None]

        with pg.transaction() as conn, conn.cursor() as cur:
            # 病人必須已存在（由病人管理頁建立）
            cur.execute("SELECT patient_id FROM patient WHERE patient_id = %s", (patient_code,))
            prow = cur.fetchone()
            if not prow:
                raise ValueError("The selected patient does not exist.")
            patient_id = prow[0]

            existing = _session_pk(cur, test_id)
            if replacing and existing is None:
                raise ValueError("The selected test does not exist.")
            if existing is not None:
                _purge_session(cur, existing)

            cur.execute(
                """INSERT INTO session
                     (capture_id, patient_id, state, action_type, started_at, test_time_sec,
                      resistance_lvl, has_baseline, sample_rate_hz, filter_version,
                      avg_power_w, max_power_w, avg_cadence_rpm, total_distance_km,
                      avg_left_balance_pct, avg_right_balance_pct, ready_at)
                   VALUES (%s,%s,'ready',%s,%s,%s,NULL,%s,%s,%s,%s,%s,%s,%s,%s,%s, now())
                   RETURNING session_id""",
                (test_id, patient_id, (action_type or "").strip() or source,
                 started_at, _duration(session),
                 bool(session.get("baselines")), session.get("sample_rate_hz"),
                 _filter_signature(session.get("filter")),
                 _mean(pedal, "power_w"),
                 max((_number(r.get("power_w")) or 0 for r in pedal), default=None),
                 _mean(pedal, "cadence_rpm"),
                 (max(distances) / 1000) if distances else None,
                 left_balance, None if left_balance is None else 100 - left_balance),
            )
            session_id = cur.fetchone()[0]

            # 通道↔肌肉
            channels = session.get("channels") or {}
            for slot, meta in channels.items():
                try:
                    channel_no = int(slot) - 1
                except (TypeError, ValueError):
                    continue
                label = str((meta or {}).get("mapping_name") or (meta or {}).get("label") or f"S{slot}")
                cur.execute(
                    """INSERT INTO session_channel (session_id, channel_no, muscle_label, sensor_serial)
                       VALUES (%s,%s,%s,%s)
                       ON CONFLICT (session_id, channel_no) DO NOTHING""",
                    (session_id, channel_no, label, (meta or {}).get("sensor_serial")),
                )

            # 基線門檻（量測設定一起存，之後收集端才能判斷相容性）
            for slot, baseline in (session.get("baselines") or {}).items():
                try:
                    channel_no = int(slot) - 1
                except (TypeError, ValueError):
                    channel_no = None
                meta = channels.get(str(slot)) or {}
                cur.execute(
                    """INSERT INTO session_baseline
                         (session_id, channel_no, action_type, base_rms_mv,
                          yellow_dev_pct, red_dev_pct, quality, method, base_time_sec,
                          mapping_name, sensor_serial, sample_rate_hz, filter_version,
                          source_path, reason)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (session_id, channel_no, action_type) DO NOTHING""",
                    (session_id, channel_no, baseline.get("protocol") or action_type or "baseline",
                     _number(baseline.get("rms_mv")),
                     _number(baseline.get("yellow_dev_pct")) or 20,
                     _number(baseline.get("red_dev_pct")) or 40,
                     str(baseline.get("quality") or "VALID").upper(),
                     baseline.get("source") or baseline.get("method") or "measured", 0,
                     baseline.get("mapping_name") or meta.get("mapping_name") or meta.get("label"),
                     baseline.get("sensor_serial") or meta.get("sensor_serial"),
                     _int(baseline.get("sample_rate_hz")) or _int(session.get("sample_rate_hz")),
                     _filter_signature(baseline.get("filter")) or _filter_signature(session.get("filter")),
                     baseline.get("source_path"), baseline.get("reason")),
                )

            # EMG 200ms 特徵（上傳時已算好）→ emg_feature
            with cur.copy(
                "COPY emg_feature (bucket_start, session_id, channel_no, rms_mv, max_rms_mv, "
                "base_rms_mv, deviation_pct, alert, quality) FROM STDIN"
            ) as copy:
                for row in session.get("emg", []):
                    t = _number(row.get("time_s"))
                    slot = row.get("slot")
                    if t is None or slot is None:
                        continue
                    rms = _number(row.get("rms_mv"))
                    copy.write_row((
                        started_at + timedelta(seconds=t), session_id, int(slot) - 1,
                        rms, _number(row.get("rms_peak_mv")) or rms, _number(row.get("base_rms_mv")),
                        _number(row.get("deviation_pct")), _alert(row.get("alert_status")),
                        str(row.get("quality") or "")[:40] or None,
                    ))

            # 踏板
            with cur.copy(
                "COPY pedal_sample (ts, session_id, total_power_w, left_power_w, right_power_w, "
                "left_balance_pct, right_balance_pct, cadence_rpm, crank_revolutions, "
                "crank_event_time, left_pedal_deg, right_pedal_deg, pedaling, quality) FROM STDIN"
            ) as copy:
                for row in pedal:
                    t = _number(row.get("time_s"))
                    if t is None:
                        continue
                    left = _number(row.get("left_balance_percent"))
                    copy.write_row((
                        started_at + timedelta(seconds=t), session_id,
                        _number(row.get("power_w")), _number(row.get("left_power_w")),
                        _number(row.get("right_power_w")), left,
                        None if left is None else 100 - left, _number(row.get("cadence_rpm")),
                        _int(row.get("crank_revolutions")), _number(row.get("crank_event_time")),
                        _number(row.get("left_pedal_deg")), _number(row.get("right_pedal_deg")),
                        _bool(row.get("pedaling")),
                        str(row.get("quality") or "")[:40] or None,
                    ))

            # 訓練台
            with cur.copy(
                "COPY trainer_sample (ts, session_id, distance_km, speed_kmh, power_w, "
                "cadence_rpm, resistance_level, resistance_native_commanded, "
                "resistance_native_reported, heart_rate_bpm, energy_kcal, quality) FROM STDIN"
            ) as copy:
                for row in trainer:
                    t = _number(row.get("time_s"))
                    if t is None:
                        continue
                    distance = _number(row.get("session_distance_meters"))
                    copy.write_row((
                        started_at + timedelta(seconds=t), session_id,
                        None if distance is None else distance / 1000, _number(row.get("speed_kph")),
                        _number(row.get("power_watts")), _number(row.get("cadence_rpm")),
                        _number(row.get("resistance_level")),
                        _number(row.get("resistance_native_commanded")),
                        _number(row.get("resistance_native_reported")),
                        _number(row.get("heart_rate_bpm")), _number(row.get("energy_kcal")),
                        str(row.get("quality") or "")[:40] or None,
                    ))

            # 原始檔記錄（檔案留磁碟）
            for kind, (path, sha, size) in saved.items():
                file_kind = kind if kind in {"emg", "pedal", "trainer", "angle"} else "meta"
                cur.execute(
                    """INSERT INTO source_file
                         (session_id, kind, original_filename, sha256, rel_path, byte_size)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (session_id, kind, sha256) DO NOTHING""",
                    (session_id, file_kind, path.name, sha, f"{test_id}/{path.name}", size),
                )

        # Finalise the raw CSVs without disturbing the test's videos/ or cache/
        # subfolders: replace only the top-level files. (A data re-save
        # invalidates the cache separately, above; uploaded videos are kept.)
        target_folder.mkdir(parents=True, exist_ok=True)
        for entry in target_folder.iterdir():
            if entry.is_file():
                entry.unlink()
        for entry in folder.iterdir():
            entry.replace(target_folder / entry.name)
        shutil.rmtree(folder, ignore_errors=True)
        return test_id
    except Exception:
        shutil.rmtree(folder, ignore_errors=True)
        raise


def replace(test_id: str, session: dict, files: dict[str, tuple[str, bytes]],
            *, action_type: str | None = None) -> str:
    return save(session, files, source="upload", test_id=test_id, action_type=action_type)


# --------------------------------------------------------------------------- #
# 檔案
# --------------------------------------------------------------------------- #
def list_files(test_id: str) -> list[dict]:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT kind, original_filename, rel_path FROM source_file "
            "WHERE session_id = (SELECT session_id FROM session WHERE capture_id = %s) "
            "AND is_current ORDER BY kind, revision DESC",
            (test_id,),
        )
        result = []
        for kind, filename, rel_path in cur.fetchall():
            path = _source_root() / rel_path
            result.append({"kind": kind, "filename": filename or path.name,
                           "size": path.stat().st_size if path.is_file() else 0})
        return result


def get_file(test_id: str, kind: str):
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT rel_path FROM source_file "
            "WHERE session_id = (SELECT session_id FROM session WHERE capture_id = %s) "
            "AND kind = %s AND is_current ORDER BY revision DESC LIMIT 1",
            (test_id, kind),
        )
        row = cur.fetchone()
    if not row:
        return None
    path = (_source_root() / row[0]).resolve()
    try:
        path.relative_to(_source_root().resolve())
    except ValueError:
        return None
    return (path.name, path.read_bytes()) if path.is_file() else None


def get_file_path(test_id: str, kind: str):
    """Return the on-disk path of a stored source file without reading it.

    Large binaries such as video must be streamed from disk (with HTTP Range
    support) rather than loaded into memory the way ``get_file`` does.
    """
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT rel_path, original_filename FROM source_file "
            "WHERE session_id = (SELECT session_id FROM session WHERE capture_id = %s) "
            "AND kind = %s AND is_current ORDER BY revision DESC LIMIT 1",
            (test_id, kind),
        )
        row = cur.fetchone()
    if not row:
        return None
    path = (_source_root() / row[0]).resolve()
    try:
        path.relative_to(_source_root().resolve())
    except ValueError:
        return None
    return (path, row[1] or path.name) if path.is_file() else None


def delete(test_id: str) -> bool:
    with pg.transaction() as conn, conn.cursor() as cur:
        session_id = _session_pk(cur, test_id)
        if session_id is None:
            return False
        _purge_session(cur, session_id)
    # The whole test lives in one guarded folder (raw CSVs + videos/ + cache/);
    # removing it takes everything with it.
    try:
        shutil.rmtree(session_directory(test_id), ignore_errors=True)
    except ValueError:
        pass
    return True


# --------------------------------------------------------------------------- #
# 讀取（重建分析文件）
# --------------------------------------------------------------------------- #
def load_session(test_id: str):
    from modules.blueprints.analysis.emg.session_analysis import add_point, compare_rms, new_session
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.session_id, s.capture_id, p.patient_id, p.name, p.sex,
                      s.started_at, s.state, s.test_time_sec,
                      s.sample_rate_hz, s.filter_version, s.patient_id, s.created_at, s.action_type
               FROM session s JOIN patient p ON p.patient_id = s.patient_id
               WHERE s.capture_id = %s""",
            (test_id,),
        )
        row = cur.fetchone()
        if not row:
            return None
        (session_id, capture_id, patient_code, name, sex, started_at, state, test_time,
         sample_rate_hz, filter_version, patient_pk, created_at, action_type) = row

        # 取樣率與濾波設定要還原，否則 session_compare 會判定「取樣率缺失／濾波不同」
        document = new_session({"patientId": patient_code, "name": name, "gender": sex}, {},
                               _number(sample_rate_hz))
        document["filter"] = filter_version
        document["started_at"] = started_at.isoformat() if started_at else ""

        # 通道
        cur.execute(
            """SELECT sc.channel_no, COALESCE(sc.muscle_label, 'S'||(sc.channel_no+1)), sc.sensor_serial
               FROM session_channel sc
               WHERE sc.session_id = %s ORDER BY sc.channel_no""",
            (session_id,),
        )
        document["channels"] = {}
        for channel_no, label, serial in cur.fetchall():
            document["channels"][str(channel_no + 1)] = {
                "label": label, "mapping_name": label, "sensor_serial": serial}

        # 本次測試的基線
        cur.execute(
            "SELECT channel_no, base_rms_mv, action_type, quality FROM session_baseline WHERE session_id = %s",
            (session_id,),
        )
        baseline_by_channel: dict[int, dict] = {}
        document["baselines"] = {}
        for channel_no, base_rms, action_type, quality in cur.fetchall():
            if channel_no is None:
                continue
            meta = document["channels"].get(str(channel_no + 1), {})
            entry = {"mapping_name": meta.get("label", ""), "rms_mv": _number(base_rms),
                     "protocol": action_type, "quality": quality,
                     "sensor_serial": meta.get("sensor_serial")}
            baseline_by_channel[int(channel_no)] = entry
            if entry["rms_mv"] is not None:
                document["baselines"][str(channel_no + 1)] = entry

        # 同病人較早測試留下的基線（依肌肉名稱對應，沿用舊行為）
        cur.execute(
            """SELECT sc.muscle_label, b.base_rms_mv, s2.created_at
               FROM session_baseline b
               JOIN session s2 ON s2.session_id = b.session_id
               LEFT JOIN session_channel sc
                      ON sc.session_id = b.session_id AND sc.channel_no = b.channel_no
               WHERE s2.patient_id = %s AND s2.session_id <> %s AND s2.created_at <= %s
               ORDER BY s2.created_at DESC, b.created_at DESC""",
            (patient_pk, session_id, created_at),
        )
        prior_by_muscle: dict[str, dict] = {}
        for muscle_name, value, recorded_at in cur.fetchall():
            key = _muscle_key(muscle_name)
            if key and key not in prior_by_muscle and (_number(value) or 0) > 1e-9:
                prior_by_muscle[key] = {"rms_mv": _number(value),
                                        "recorded_at": recorded_at.isoformat() if recorded_at else ""}
        document["prior_baselines"] = {
            slot: prior_by_muscle[_muscle_key(meta.get("label"))]
            for slot, meta in document["channels"].items()
            if _muscle_key(meta.get("label")) in prior_by_muscle
        }

        # EMG 特徵
        cur.execute(
            """SELECT channel_no, bucket_start, rms_mv, max_rms_mv, base_rms_mv, deviation_pct, alert, quality
               FROM emg_feature WHERE session_id = %s ORDER BY channel_no, bucket_start""",
            (session_id,),
        )
        for channel_no, bucket, rms, peak, base, deviation, alert, quality in cur.fetchall():
            elapsed = (bucket - started_at).total_seconds() if (bucket and started_at) else 0.0
            baseline = _number(base)
            # 重算 comparison 作為權威值（與舊版一致），資料庫的 alert 另外帶回
            comparison = compare_rms(_number(rms), baseline)
            slot = str(channel_no + 1)
            muscle_key = _muscle_key(document["channels"].get(slot, {}).get("label"))
            has_reference = (int(channel_no) in baseline_by_channel) or (muscle_key in prior_by_muscle)
            stored_quality = str(quality or "").strip()
            quality_labels = {
                "NO_BASELINE": "本次測試未套用基準" if has_reference else "無基準值",
                "BASELINE_INCOMPATIBLE": "基準不相容",
                "BASELINE_TOO_LOW": "基準值過低",
                "INSUFFICIENT_DATA": "EMG 資料不足",
            }
            point_quality = (quality_labels.get(stored_quality.upper())
                             or (comparison["quality"]
                                 if stored_quality.upper() in {"", "VALID", "UNKNOWN"} else stored_quality))
            if baseline is None and has_reference and point_quality == "無基準值":
                point_quality = "本次測試未套用基準"
            add_point(document, "emg", {
                "time_s": float(elapsed), "slot": channel_no + 1, "rms_mv": _number(rms),
                "rms_peak_mv": _number(peak), "base_rms_mv": baseline,
                "deviation_pct": _number(deviation), "alert_status": alert,
                **{k: v for k, v in comparison.items() if k != "quality"}, "quality": point_quality})

        # 踏板
        cur.execute(
            """SELECT ts, total_power_w, left_power_w, right_power_w, left_balance_pct,
                      right_balance_pct, cadence_rpm, crank_revolutions, crank_event_time,
                      left_pedal_deg, right_pedal_deg, pedaling, quality
               FROM pedal_sample WHERE session_id = %s ORDER BY ts""",
            (session_id,),
        )
        for (ts, total, left, right, left_pct, right_pct, cadence, revolutions, event_time,
             left_deg, right_deg, pedaling, quality) in cur.fetchall():
            elapsed = (ts - started_at).total_seconds() if (ts and started_at) else 0.0
            add_point(document, "pedal", {
                "time_s": float(elapsed), "timestamp": float(elapsed), "power_w": _number(total),
                "left_power_w": _number(left), "right_power_w": _number(right),
                "left_balance_percent": _number(left_pct), "right_balance_percent": _number(right_pct),
                "cadence_rpm": _number(cadence), "crank_revolutions": _int(revolutions),
                "crank_event_time": _number(event_time), "left_pedal_deg": _number(left_deg),
                "right_pedal_deg": _number(right_deg), "pedaling": pedaling,
                "quality": str(quality or "UNKNOWN")})

        # 訓練台
        cur.execute(
            """SELECT ts, distance_km, speed_kmh, power_w, cadence_rpm, resistance_level,
                      resistance_native_commanded, resistance_native_reported,
                      heart_rate_bpm, energy_kcal, quality
               FROM trainer_sample WHERE session_id = %s ORDER BY ts""",
            (session_id,),
        )
        for (ts, distance, speed, power, cadence, resistance, native_commanded,
             native_reported, heart_rate, energy, quality) in cur.fetchall():
            elapsed = (ts - started_at).total_seconds() if (ts and started_at) else 0.0
            add_point(document, "trainer", {
                "time_s": float(elapsed),
                "session_distance_meters": None if distance is None else _number(distance) * 1000,
                "speed_kph": _number(speed), "power_watts": _number(power),
                "cadence_rpm": _number(cadence), "resistance_level": _number(resistance),
                "resistance_native_commanded": _number(native_commanded),
                "resistance_native_reported": _number(native_reported),
                "heart_rate_bpm": _number(heart_rate), "energy_kcal": _number(energy),
                "quality": str(quality or "UNKNOWN")})

    meta = {"session_id": capture_id, "patient_id": patient_code, "patient_name": name,
            "test_item": action_type or "",
            "started_at": document["started_at"],
            "source": "upload" if list_files(test_id) else "qt",
            "status": state or "completed", "duration_seconds": _number(test_time)}
    return (meta, document)


def list_sessions(patient_id: str | None = None) -> list[dict]:
    where = "WHERE p.patient_id = %s" if patient_id else ""
    params = (patient_id,) if patient_id else ()
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT s.capture_id, p.patient_id, COALESCE(p.name, ''),
                       to_char(s.started_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS'),
                       COALESCE(s.state::text, 'completed'), s.test_time_sec,
                       (SELECT count(*) FROM source_file f WHERE f.session_id = s.session_id),
                       (SELECT count(DISTINCT channel_no) FROM emg_feature e WHERE e.session_id = s.session_id),
                       (SELECT count(*) FROM pedal_sample pd WHERE pd.session_id = s.session_id),
                       (SELECT count(*) FROM trainer_sample td WHERE td.session_id = s.session_id),
                       (SELECT count(*) FROM session_baseline b WHERE b.session_id = s.session_id),
                       s.action_type
                FROM session s JOIN patient p ON p.patient_id = s.patient_id
                {where}
                ORDER BY s.created_at DESC""",
            params,
        )
        keys = ["session_id", "patient_id", "name", "started_at", "status", "duration_seconds",
                "file_count", "emg_count", "pedal_count", "trainer_count", "baseline_count", "test_item"]
        return [{**dict(zip(keys, row)), "source": "upload" if row[6] else "qt"} for row in cur.fetchall()]
