"""測試資料的讀寫：一次測試分散在多個資料表，這裡負責組合與拆分。"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from werkzeug.utils import secure_filename

from modules.common import EMG_TIME_SCALE_SQL, LOCAL_TIMEZONE, emg_time_scale, finite, format_local_time
from modules.services import pg, video_jobs
from modules.services.analysis_cache import SESSIONS_ROOT, session_directory
from modules.services.analysis_cache import invalidate as invalidate_analysis_cache
from modules.services.file_storage import temporary_files

BASELINE_TEST_ITEM = "EMG 20 秒基準"  # 桌面板「測量 20 秒基準」上傳時的測試項目

# 測試秒數：各資料流最後一筆的時間取最大值，EMG 先換成實際秒數；只有基準值的測試沿用儲存的秒數。
DURATION_SQL = f"""COALESCE(round(extract(epoch FROM GREATEST(
    (SELECT max(d.bucket_start) - s.started_at FROM emg_feature d WHERE d.session_id = s.session_id)
        * {EMG_TIME_SCALE_SQL},
    (SELECT max(d.ts) - s.started_at FROM pedal_sample d WHERE d.session_id = s.session_id),
    (SELECT max(d.ts) - s.started_at FROM trainer_sample d WHERE d.session_id = s.session_id))))::int,
    s.test_time_sec)"""

_ALERT_MAP = {
    "green": "green", "normal": "green", "正常": "green",
    "yellow": "yellow", "warning": "yellow", "注意": "yellow",
    "red": "red", "focus": "red", "alert": "red", "異常": "red",
}


def _whole(value) -> int | None:
    number = finite(value)
    return None if number is None else int(number)


def _bool(value):
    if isinstance(value, bool):
        return value
    if value is None or value == "":
        return None
    return str(value).strip().casefold() in {"1", "true", "yes", "y", "t"}


def _muscle_key(value) -> str:
    return re.sub(r"\s+", "", str(value or "")).casefold()


def _filter_signature(filter_settings) -> str | None:
    if not isinstance(filter_settings, dict) or not filter_settings:
        return None
    return json.dumps(filter_settings, sort_keys=True, ensure_ascii=False, allow_nan=False)


def _alert(value) -> str:
    return _ALERT_MAP.get(str(value or "").strip().casefold(), "unknown")


def _started_at(session: dict) -> datetime:
    try:
        value = datetime.fromisoformat(str(session.get("started_at", "")).replace("Z", "+00:00"))
    except ValueError:
        value = datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=LOCAL_TIMEZONE)
    return value.astimezone(timezone.utc)


def source_root() -> Path:
    SESSIONS_ROOT.mkdir(parents=True, exist_ok=True)
    return SESSIONS_ROOT


def _mean(rows: list[dict], field: str):
    values = [v for row in rows if (v := finite(row.get(field))) is not None]
    return sum(values) / len(values) if values else None


def _duration(session: dict) -> int | None:
    values = [finite(row.get("time_s")) for stream in ("emg", "pedal", "trainer")
              for row in session.get(stream, [])]
    values = [v for v in values if v is not None]
    return int(max(values)) if values else None


def session_pk(cur, capture_id: str):
    cur.execute("SELECT session_id FROM session WHERE capture_id = %s", (capture_id,))
    row = cur.fetchone()
    return row[0] if row else None


def source_sha256(test_id: str, kind: str) -> str | None:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT f.sha256 FROM source_file f JOIN session s USING (session_id)
               WHERE s.capture_id = %s AND f.kind = %s AND f.is_current
               ORDER BY f.revision DESC LIMIT 1""",
            (test_id, kind),
        )
        row = cur.fetchone()
        return row[0] if row else None


def _read_channels(cur, session_id: int) -> dict:
    cur.execute(
        """SELECT channel_no, COALESCE(muscle_label, 'S'||(channel_no+1)), sensor_serial
           FROM session_channel WHERE session_id = %s ORDER BY channel_no""",
        (session_id,),
    )
    return {str(number + 1): {"label": label, "mapping_name": label, "sensor_serial": serial}
            for number, label, serial in cur.fetchall()}


def exists(test_id: str) -> bool:
    with pg.connect() as conn, conn.cursor() as cur:
        return session_pk(cur, test_id) is not None


def channels(test_id: str) -> dict:
    with pg.connect() as conn, conn.cursor() as cur:
        return _read_channels(cur, session_pk(cur, test_id))


def purge_session(cur, session_id: int) -> None:
    """刪除測試在各資料表的資料。"""
    for table in ("emg_sample", "emg_feature", "pedal_sample", "trainer_sample"):
        cur.execute(f"DELETE FROM {table} WHERE session_id = %s", (session_id,))
    cur.execute("DELETE FROM session WHERE session_id = %s", (session_id,))


def save(session: dict, files: dict[str, tuple[str, bytes]], *, source: str = "upload",
         test_id: str | None = None, capture_id: str | None = None,
         action_type: str | None = None) -> str:

    """以單一交易寫入測試、通道、基準值、時間序列與原始檔紀錄，失敗時還原資料庫。

    原始檔在交易提交後才替換；這一步失敗時，資料庫與舊檔案都不會還原。
    """
    patient_code = str((session.get("subject") or {}).get("patientId") or "").strip()
    if not patient_code:
        raise ValueError("A patient ID is required.")
    replacing = test_id is not None
    test_id = test_id or capture_id or f"TEST-{uuid4()}"
    started_at = _started_at(session)
    root = source_root().resolve()
    target_folder = (root / test_id).resolve()
    if target_folder.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    if replacing:
        invalidate_analysis_cache(test_id)
    folder = root / f".staging-{uuid4()}"
    folder.mkdir()
    saved: dict[str, tuple[Path, str, int]] = {}
    try:
        for kind, (filename, content) in files.items():
            path = folder / (secure_filename(filename) or f"{kind}.csv")
            path.write_bytes(content)
            saved[kind] = (path, hashlib.sha256(content).hexdigest(), len(content))

        pedal = session.get("pedal", [])
        trainer = session.get("trainer", [])
        left_balance = _mean(pedal, "left_balance_percent")
        distances = [v for row in trainer if (v := finite(row.get("session_distance_meters"))) is not None]

        with pg.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT patient_id FROM patient WHERE patient_id = %s", (patient_code,))
            prow = cur.fetchone()
            if not prow:
                raise ValueError("The selected patient does not exist.")
            patient_id = prow[0]

            existing = session_pk(cur, test_id)
            if replacing and existing is None:
                raise ValueError("The selected test does not exist.")
            if existing is not None:
                purge_session(cur, existing)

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
                 max((finite(r.get("power_w")) or 0 for r in pedal), default=None),
                 _mean(pedal, "cadence_rpm"),
                 (max(distances) / 1000) if distances else None,
                 left_balance, None if left_balance is None else 100 - left_balance),
            )
            session_id = cur.fetchone()[0]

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
                     finite(baseline.get("rms_mv")),
                     finite(baseline.get("yellow_dev_pct")) or 20,
                     finite(baseline.get("red_dev_pct")) or 40,
                     str(baseline.get("quality") or "VALID").upper(),
                     baseline.get("source") or baseline.get("method") or "measured", 0,
                     baseline.get("mapping_name") or meta.get("mapping_name") or meta.get("label"),
                     baseline.get("sensor_serial") or meta.get("sensor_serial"),
                     _whole(baseline.get("sample_rate_hz")) or _whole(session.get("sample_rate_hz")),
                     _filter_signature(baseline.get("filter")) or _filter_signature(session.get("filter")),
                     baseline.get("source_path"), baseline.get("reason")),
                )

            _write_streams(cur, session_id, session, started_at, {"emg", "pedal", "trainer"})

            for kind, (path, sha, size) in saved.items():
                file_kind = kind if kind in {"emg", "pedal", "trainer", "angle"} else "meta"
                cur.execute(
                    """INSERT INTO source_file
                         (session_id, kind, original_filename, sha256, rel_path, byte_size)
                       VALUES (%s,%s,%s,%s,%s,%s)
                       ON CONFLICT (session_id, kind, sha256) DO NOTHING""",
                    (session_id, file_kind, path.name, sha, f"{test_id}/{path.name}", size),
                )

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
    with video_jobs.edit(test_id):
        return save(session, files, source="upload", test_id=test_id, action_type=action_type)


def supplement(test_id: str, document: dict, files: dict[str, tuple[str, bytes]]) -> None:
    """只更新提供的資料流與原始檔；保留其他資料流、基準值與測試身分。呼叫端須持有測試鎖。"""
    kinds = set(files)
    if not kinds or not kinds <= {"emg", "pedal", "trainer"}:
        raise ValueError("請選擇 EMG、踏板或訓練器 CSV。")
    directory = session_directory(test_id)
    directory.mkdir(parents=True, exist_ok=True)
    staged = {}
    committed = False
    try:
        for kind, (filename, content) in files.items():
            path = directory / f"{kind}-{uuid4().hex}.csv"
            staged[kind] = path
            path.write_bytes(content)
        with pg.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT session_id, started_at FROM session WHERE capture_id = %s FOR UPDATE", (test_id,))
            found = cur.fetchone()
            if not found:
                raise ValueError("找不到指定的測試紀錄。")
            identifier, started_at = found
            tables = {"emg": ("emg_sample", "emg_feature"), "pedal": ("pedal_sample",), "trainer": ("trainer_sample",)}
            for kind in kinds:
                for table in tables[kind]:
                    cur.execute(f"DELETE FROM {table} WHERE session_id = %s", (identifier,))
            if "emg" in kinds:
                cur.execute("UPDATE session SET sample_rate_hz = %s, filter_version = %s WHERE session_id = %s",
                            (document.get("sample_rate_hz"), _filter_signature(document.get("filter")), identifier))
                for slot, meta in document.get("channels", {}).items():
                    cur.execute(
                        """INSERT INTO session_channel (session_id, channel_no, muscle_label, sensor_serial)
                           VALUES (%s,%s,%s,%s) ON CONFLICT (session_id, channel_no) DO UPDATE
                           SET muscle_label = EXCLUDED.muscle_label, sensor_serial = EXCLUDED.sensor_serial""",
                        (identifier, int(slot) - 1, meta.get("mapping_name") or meta.get("label") or f"S{slot}",
                         meta.get("sensor_serial")))
            _write_streams(cur, identifier, document, started_at, kinds)
            if "pedal" in kinds:
                pedal = document.get("pedal", [])
                left = _mean(pedal, "left_balance_percent")
                cur.execute(
                    """UPDATE session SET avg_power_w = %s, max_power_w = %s, avg_cadence_rpm = %s,
                       avg_left_balance_pct = %s, avg_right_balance_pct = %s WHERE session_id = %s""",
                    (_mean(pedal, "power_w"), max((finite(r.get("power_w")) or 0 for r in pedal), default=None),
                     _mean(pedal, "cadence_rpm"), left, None if left is None else 100 - left, identifier))
            if "trainer" in kinds:
                distances = [v for row in document.get("trainer", [])
                             if (v := finite(row.get("session_distance_meters"))) is not None]
                cur.execute("UPDATE session SET total_distance_km = %s WHERE session_id = %s",
                            (max(distances) / 1000 if distances else None, identifier))
            cur.execute(f"UPDATE session s SET test_time_sec = {DURATION_SQL} WHERE s.session_id = %s", (identifier,))
            for kind, (filename, content) in files.items():
                cur.execute("UPDATE source_file SET is_current = FALSE WHERE session_id = %s AND kind::text = %s",
                            (identifier, kind))
                cur.execute(
                    """INSERT INTO source_file
                         (session_id, kind, original_filename, sha256, rel_path, byte_size, revision)
                       SELECT %s, %s, %s, %s, %s, %s, COALESCE(MAX(revision), 0) + 1
                       FROM source_file WHERE session_id = %s AND kind::text = %s
                       ON CONFLICT (session_id, kind, sha256) DO UPDATE SET
                         is_current = TRUE, rel_path = EXCLUDED.rel_path,
                         original_filename = EXCLUDED.original_filename, byte_size = EXCLUDED.byte_size""",
                    (identifier, kind, filename, hashlib.sha256(content).hexdigest(),
                     f"{test_id}/{staged[kind].name}", len(content), identifier, kind))
        committed = True
    finally:
        if not committed:
            for path in staged.values():
                path.unlink(missing_ok=True)
        invalidate_analysis_cache(test_id)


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
            path = source_root() / rel_path
            result.append({"kind": kind, "filename": filename or path.name,
                           "size": path.stat().st_size if path.is_file() else 0})
        return result


def get_file(test_id: str, kind: str):
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT rel_path FROM source_file "
            "WHERE session_id = (SELECT session_id FROM session WHERE capture_id = %s) "
            "AND kind::text = %s AND is_current ORDER BY revision DESC LIMIT 1",
            (test_id, kind),
        )
        row = cur.fetchone()
    if not row:
        return None
    path = (source_root() / row[0]).resolve()
    try:
        path.relative_to(source_root().resolve())
    except ValueError:
        return None
    return (path.name, path.read_bytes()) if path.is_file() else None


@contextmanager
def source_paths(test_id: str, *kinds: str):
    """把原始 CSV 複製到暫存資料夾再計算，避免計算途中檔案被換掉；缺少的種類不列入。"""
    with temporary_files() as temp_path:
        paths = {}
        for kind in kinds:
            found = get_file(test_id, kind)
            if found is not None:
                paths[kind] = temp_path(f"{kind}.csv")
                paths[kind].write_bytes(found[1])
        yield paths


def rename(test_id: str, test_item: str) -> str | None:
    """修改測試項目，回傳受測者編號；找不到測試時回傳 None。"""
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE session SET action_type = %s WHERE capture_id = %s RETURNING patient_id",
                    (test_item, test_id))
        row = cur.fetchone()
        return row[0] if row else None


def delete(test_id: str) -> bool:
    with video_jobs.edit(test_id):
        with pg.connect() as conn, conn.cursor() as cur:
            session_id = session_pk(cur, test_id)
            if session_id is None:
                return False
            purge_session(cur, session_id)
        try:
            shutil.rmtree(session_directory(test_id), ignore_errors=True)
        except ValueError:
            pass
        return True


def is_baseline_test(test_item: str | None, baseline_count: int) -> bool:
    """收集端的 20 秒基準測量：只用來保存基準值，不做騎乘分析。"""
    return baseline_count > 0 and (test_item or "").strip() == BASELINE_TEST_ITEM


def load_session(test_id: str):
    """讀出一次測試的完整內容，時間一律換算成從起點起算的秒數。"""
    from modules.blueprints.analysis.emg.session_analysis import add_point, compare_rms, new_session
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT s.session_id, s.capture_id, p.patient_id, p.name, p.sex,
                      s.started_at, s.state, {DURATION_SQL},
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

        document = new_session({"patientId": patient_code, "name": name, "gender": sex}, {},
                               finite(sample_rate_hz))
        document["filter"] = filter_version
        document["started_at"] = format_local_time(started_at)

        document["channels"] = _read_channels(cur, session_id)

        cur.execute(
            """SELECT channel_no, base_rms_mv, action_type, quality, yellow_dev_pct, red_dev_pct
               FROM session_baseline WHERE session_id = %s""",
            (session_id,),
        )
        baseline_by_channel: dict[int, dict] = {}
        document["baselines"] = {}
        for channel_no, base_rms, protocol, quality, yellow_pct, red_pct in cur.fetchall():
            if channel_no is None:
                continue
            meta = document["channels"].get(str(channel_no + 1), {})
            entry = {"mapping_name": meta.get("label", ""), "rms_mv": finite(base_rms),
                     "protocol": protocol, "quality": quality,
                     "yellow_dev_pct": finite(yellow_pct), "red_dev_pct": finite(red_pct),
                     "sensor_serial": meta.get("sensor_serial")}
            baseline_by_channel[int(channel_no)] = entry
            if entry["rms_mv"] is not None:
                document["baselines"][str(channel_no + 1)] = entry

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
            if key and key not in prior_by_muscle and (finite(value) or 0) > 1e-9:
                prior_by_muscle[key] = {"rms_mv": finite(value),
                                        "recorded_at": format_local_time(recorded_at)}
        document["prior_baselines"] = {
            slot: prior_by_muscle[_muscle_key(meta.get("label"))]
            for slot, meta in document["channels"].items()
            if _muscle_key(meta.get("label")) in prior_by_muscle
        }

        cur.execute(
            """SELECT channel_no, bucket_start, rms_mv, max_rms_mv, base_rms_mv, deviation_pct, alert, quality
               FROM emg_feature WHERE session_id = %s ORDER BY channel_no, bucket_start""",
            (session_id,),
        )
        emg_scale = emg_time_scale(sample_rate_hz)
        for channel_no, bucket, rms, peak, base, deviation, alert, quality in cur.fetchall():
            elapsed = (bucket - started_at).total_seconds() * emg_scale if (bucket and started_at) else 0.0
            baseline = finite(base)
            comparison = compare_rms(finite(rms), baseline)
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
                "time_s": float(elapsed), "slot": channel_no + 1, "rms_mv": finite(rms),
                "rms_peak_mv": finite(peak), "base_rms_mv": baseline,
                "deviation_pct": finite(deviation), "alert_status": alert,
                **{k: v for k, v in comparison.items() if k != "quality"}, "quality": point_quality})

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
                "time_s": float(elapsed), "timestamp": float(elapsed), "power_w": finite(total),
                "left_power_w": finite(left), "right_power_w": finite(right),
                "left_balance_percent": finite(left_pct), "right_balance_percent": finite(right_pct),
                "cadence_rpm": finite(cadence), "crank_revolutions": _whole(revolutions),
                "crank_event_time": finite(event_time), "left_pedal_deg": finite(left_deg),
                "right_pedal_deg": finite(right_deg), "pedaling": pedaling,
                "quality": str(quality or "UNKNOWN")})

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
                "session_distance_meters": None if distance is None else finite(distance) * 1000,
                "speed_kph": finite(speed), "power_watts": finite(power),
                "cadence_rpm": finite(cadence), "resistance_level": finite(resistance),
                "resistance_native_commanded": finite(native_commanded),
                "resistance_native_reported": finite(native_reported),
                "heart_rate_bpm": finite(heart_rate), "energy_kcal": finite(energy),
                "quality": str(quality or "UNKNOWN")})

    meta = {"session_id": capture_id, "patient_id": patient_code, "patient_name": name,
            "test_item": action_type or "",
            "started_at": document["started_at"],
            "source": "upload" if list_files(test_id) else "qt",
            "status": state or "completed", "duration_seconds": finite(test_time)}
    return (meta, document)


def list_sessions(patient_id: str | None = None) -> list[dict]:
    where = "WHERE p.patient_id = %s" if patient_id else ""
    params = (patient_id,) if patient_id else ()
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT s.capture_id, p.patient_id, COALESCE(p.name, ''),
                       to_char(s.started_at AT TIME ZONE 'Asia/Taipei', 'YYYY-MM-DD"T"HH24:MI:SS'),
                       COALESCE(s.state::text, 'completed'), {DURATION_SQL},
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


def _write_streams(cur, session_id: int, session: dict, started_at: datetime, kinds: set[str]) -> None:
    with cur.copy(
        "COPY emg_feature (bucket_start, session_id, channel_no, rms_mv, max_rms_mv, "
        "base_rms_mv, deviation_pct, alert, quality) FROM STDIN"
    ) as copy:
        for row in session.get("emg", []) if "emg" in kinds else []:
            t = finite(row.get("time_s"))
            slot = row.get("slot")
            if t is None or slot is None:
                continue
            rms = finite(row.get("rms_mv"))
            copy.write_row((
                started_at + timedelta(seconds=t), session_id, int(slot) - 1,
                rms, finite(row.get("rms_peak_mv")) or rms, finite(row.get("base_rms_mv")),
                finite(row.get("deviation_pct")), _alert(row.get("alert_status")),
                str(row.get("quality") or "")[:40] or None,
            ))

    with cur.copy(
        "COPY pedal_sample (ts, session_id, total_power_w, left_power_w, right_power_w, "
        "left_balance_pct, right_balance_pct, cadence_rpm, crank_revolutions, "
        "crank_event_time, left_pedal_deg, right_pedal_deg, pedaling, quality) FROM STDIN"
    ) as copy:
        for row in session.get("pedal", []) if "pedal" in kinds else []:
            t = finite(row.get("time_s"))
            if t is None:
                continue
            left = finite(row.get("left_balance_percent"))
            copy.write_row((
                started_at + timedelta(seconds=t), session_id,
                finite(row.get("power_w")), finite(row.get("left_power_w")),
                finite(row.get("right_power_w")), left,
                None if left is None else 100 - left, finite(row.get("cadence_rpm")),
                _whole(row.get("crank_revolutions")), finite(row.get("crank_event_time")),
                finite(row.get("left_pedal_deg")), finite(row.get("right_pedal_deg")),
                _bool(row.get("pedaling")),
                str(row.get("quality") or "")[:40] or None,
            ))

    with cur.copy(
        "COPY trainer_sample (ts, session_id, distance_km, speed_kmh, power_w, "
        "cadence_rpm, resistance_level, resistance_native_commanded, "
        "resistance_native_reported, heart_rate_bpm, energy_kcal, quality) FROM STDIN"
    ) as copy:
        for row in session.get("trainer", []) if "trainer" in kinds else []:
            t = finite(row.get("time_s"))
            if t is None:
                continue
            distance = finite(row.get("session_distance_meters"))
            copy.write_row((
                started_at + timedelta(seconds=t), session_id,
                None if distance is None else distance / 1000, finite(row.get("speed_kph")),
                finite(row.get("power_watts")), finite(row.get("cadence_rpm")),
                finite(row.get("resistance_level")),
                finite(row.get("resistance_native_commanded")),
                finite(row.get("resistance_native_reported")),
                finite(row.get("heart_rate_bpm")), finite(row.get("energy_kcal")),
                str(row.get("quality") or "")[:40] or None,
            ))
