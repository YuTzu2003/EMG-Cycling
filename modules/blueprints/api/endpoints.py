"""裝置 API：Qt 收集端「存本地 + 上傳伺服器」用的端點。

驗證：HTTP 標頭 ``Authorization: Bearer <token>``（token 由
``scripts/manage_auth.py create-token`` 產生，資料庫只存 SHA-256）。
因為不是 cookie 驗證，所以不走 CSRF（已在 app 層對 /api/ 豁免）。

端點：
    GET  /api/v1/ping              連線與 token 測試
    GET  /api/v1/patients          病人清單
    POST /api/v1/uploads           上傳一次測試的原始 CSV（multipart/form-data）
    GET  /api/v1/baselines         某病人的歷次基準測試（供 Qt「從伺服器取得基準」）
    GET  /api/v1/baselines/<id>    某次測試的逐肌肉基準值

/api/v1/uploads 欄位：
    patient_code  必填，病人代碼（必須已在網站建立）
    capture_id    選填，收集端的唯一識別碼；重複上傳同一個會直接回報 exists
    emg / pedal / trainer / angle  原始 CSV 檔（至少要有一個）

肌肉命名慣例（跨端唯一來源）：``session_channel.muscle_label``
一律存 ``"{english_name}|{abbreviation}"``，和 Qt ``mappingIdentity()``、
``importers._channels()`` 的 ``mapping_name`` 完全相同。基準 API 以此字串回傳
``muscle_name``，並同時附上 ``channel_no`` / ``slot``，讓收集端可以確定對應。
"""
from __future__ import annotations

import csv
import json
import re
from pathlib import Path

from flask import Blueprint, g, jsonify, request

from modules.blueprints.analysis.emg.importers import attach_pedal_csv, import_emg_csv
from modules.blueprints.analysis.emg.sensor_mapping import loadMappings
from modules.blueprints.analysis.emg.session_analysis import add_point, new_session
from modules.services import auth, pg
from modules.services.file_storage import temporary_files
from modules.services.normalized_sessions import save as _save

api_bp = Blueprint("api", __name__, url_prefix="/api/v1")
ROOT = Path(__file__).resolve().parents[3]
KINDS = ("emg", "pedal", "trainer", "angle")


@api_bp.get("/ping")
@auth.token_required
def ping():
    actor = getattr(g, "api_actor", {}) or {}
    return jsonify({"ok": True, "device": actor.get("label"), "user": actor.get("username")})


@api_bp.get("/patients")
@auth.token_required
def patients():
    """收集端取得病人清單（取代 Qt 直連資料庫撈 Patients 表）。"""
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT patient_id, name, sex, notes FROM patient ORDER BY name, patient_id"
        )
        rows = [{"patient_code": r[0], "name": r[1], "gender": r[2], "notes": r[3]}
                for r in cur.fetchall()]
    return jsonify({"ok": True, "patients": rows, "count": len(rows)})


def _filter_dict(filter_version):
    """``session.filter_version``（正規化 JSON）→ dict，供收集端做相容性比對。"""
    if not filter_version:
        return None
    try:
        value = json.loads(filter_version)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) and value else None


def _incoming_baselines(raw: str | None) -> dict:
    """收集端隨上傳帶來的基準值（``{slot: BaselineRecord}`` 的 JSON）。

    這些值讓伺服器能算出偏離百分比與警示色（原本 Qt 自己算、寫進 SQL Server），
    並存進 ``session_baseline`` 供下次「從伺服器取得基準」使用。
    """
    if not (raw or "").strip():
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"baselines 不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("baselines 必須是以 slot 為鍵的物件。")
    if len(data) > 64:
        raise ValueError("baselines 筆數異常（超過 64 個通道）。")
    cleaned: dict[str, dict] = {}
    for slot, record in data.items():
        try:
            slot_no = int(slot)
        except (TypeError, ValueError):
            raise ValueError(f"baselines 的 slot「{slot}」不是整數。") from None
        if not isinstance(record, dict):
            raise ValueError(f"baselines[{slot}] 必須是物件。")
        try:
            rms_mv = float(record.get("rms_mv"))
        except (TypeError, ValueError):
            raise ValueError(f"baselines[{slot}] 的 rms_mv 不是數字。") from None
        if not (rms_mv > 1e-9) or rms_mv != rms_mv:
            continue                                    # 無效基準直接忽略，不讓它進資料庫
        filters = record.get("filter")
        cleaned[str(slot_no)] = {
            "rms_mv": rms_mv,
            "mapping_name": str(record.get("mapping_name") or ""),
            "sensor_serial": str(record.get("sensor_serial") or ""),
            "sample_rate_hz": record.get("sample_rate_hz"),
            "filter": filters if isinstance(filters, dict) else None,
            "protocol": str(record.get("protocol") or ""),
            "source": str(record.get("source") or record.get("method") or "measured"),
            "quality": str(record.get("quality") or "VALID").upper(),
            "reason": record.get("reason") or None,
            "source_path": record.get("source_path") or None,
            "yellow_dev_pct": record.get("yellow_dev_pct"),
            "red_dev_pct": record.get("red_dev_pct"),
        }
    return cleaned


def _baseline_metadata(sample_rate_hz, filter_version, sids):
    """量測設定三件組；缺任何一項就回 None（收集端會改走「人工確認」路徑）。"""
    filters = _filter_dict(filter_version)
    if not sample_rate_hz or not filters or not sids:
        return None
    return {"sample_rate_hz": float(sample_rate_hz), "filter": filters, "sids": sids}


@api_bp.get("/baselines")
@auth.token_required
def baseline_sessions():
    """某病人歷次「有基準值」的測試清單，給收集端挑一筆套用。"""
    patient_code = (request.args.get("patient_code") or "").strip()
    if not patient_code:
        return jsonify({"ok": False, "error": "缺少 patient_code。"}), 400
    try:
        limit = max(1, min(int(request.args.get("limit", 20)), 100))
    except (TypeError, ValueError):
        limit = 20

    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT patient_id FROM patient WHERE patient_id = %s", (patient_code,))
        row = cur.fetchone()
        if row is None:
            return jsonify({"ok": False, "error": f"找不到病人 {patient_code}。"}), 404
        patient_pk = row[0]

        cur.execute(
            """SELECT s.session_id, s.capture_id, s.created_at,
                      coalesce(max(b.sample_rate_hz), s.sample_rate_hz) AS sample_rate_hz,
                      coalesce(max(b.filter_version), s.filter_version) AS filter_version,
                      s.action_type,
                      count(*) AS muscle_count,
                      string_agg(DISTINCT coalesce(b.action_type, ''), ' / ') AS protocols
               FROM session s
               JOIN session_baseline b ON b.session_id = s.session_id
               WHERE s.patient_id = %s AND s.state = 'ready'
                 AND b.channel_no IS NOT NULL AND b.base_rms_mv > 1e-9
                 AND upper(coalesce(b.quality, '')) IN ('', 'VALID')
               GROUP BY s.session_id, s.capture_id, s.created_at, s.sample_rate_hz,
                        s.filter_version, s.action_type
               ORDER BY s.created_at DESC
               LIMIT %s""",
            (patient_pk, limit),
        )
        sessions = cur.fetchall()
        if not sessions:
            return jsonify({"ok": True, "baselines": [], "count": 0})

        ids = [item[0] for item in sessions]
        cur.execute(
            """SELECT b.session_id, b.channel_no,
                      coalesce(b.sensor_serial, sc.sensor_serial)
               FROM session_baseline b
               LEFT JOIN session_channel sc
                      ON sc.session_id = b.session_id AND sc.channel_no = b.channel_no
               WHERE b.session_id = ANY(%s) AND b.channel_no IS NOT NULL
               ORDER BY b.channel_no""",
            (ids,),
        )
        sids_by_session: dict[int, dict[str, str]] = {}
        for session_id, channel_no, serial in cur.fetchall():
            if serial:
                sids_by_session.setdefault(session_id, {})[str(int(channel_no) + 1)] = serial

    payload = []
    for (session_id, capture_id, created_at, sample_rate_hz, filter_version,
         action_type, muscle_count, protocols) in sessions:
        protocol = (protocols or "").strip(" /") or (action_type or "")
        payload.append({
            "test_id": capture_id,
            "created_at": created_at.isoformat() if created_at else "",
            "action_type": protocol,
            "muscle_count": int(muscle_count),
            "metadata": _baseline_metadata(sample_rate_hz, filter_version,
                                           sids_by_session.get(session_id)),
        })
    return jsonify({"ok": True, "baselines": payload, "count": len(payload)})


@api_bp.get("/baselines/<path:capture_id>")
@auth.token_required
def baseline_rows(capture_id: str):
    """某次測試的逐肌肉基準值（``muscle_name`` 為 ``english|abbrev``）。"""
    capture_id = (capture_id or "").strip()
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT session_id, sample_rate_hz, filter_version, created_at
               FROM session WHERE capture_id = %s AND state = 'ready'""",
            (capture_id,),
        )
        row = cur.fetchone()
        if row is None:
            return jsonify({"ok": False, "error": f"找不到測試 {capture_id}。"}), 404
        session_id, sample_rate_hz, filter_version, created_at = row

        cur.execute(
            """SELECT b.channel_no,
                      coalesce(b.mapping_name, sc.muscle_label) AS muscle_name,
                      b.base_rms_mv, b.quality, b.action_type,
                      coalesce(b.sensor_serial, sc.sensor_serial), b.method,
                      b.sample_rate_hz, b.filter_version
               FROM session_baseline b
               LEFT JOIN session_channel sc
                      ON sc.session_id = b.session_id AND sc.channel_no = b.channel_no
               WHERE b.session_id = %s AND b.channel_no IS NOT NULL
               ORDER BY b.channel_no""",
            (session_id,),
        )
        rows = cur.fetchall()
        cur.execute(
            """SELECT channel_no, sensor_serial FROM session_channel
               WHERE session_id = %s ORDER BY channel_no""",
            (session_id,),
        )
        sids = {str(int(no) + 1): serial for no, serial in cur.fetchall() if serial}

    payload = [{
        "slot": int(channel_no) + 1,
        "channel_no": int(channel_no),
        "muscle_name": muscle_name or f"S{int(channel_no) + 1:02d}",
        "rms_mv": float(base_rms) if base_rms is not None else None,
        "quality": (quality or "UNKNOWN").upper(),
        "protocol": action_type or "",
        "sensor_serial": serial or "",
        "method": method or "",
        # 基線自己的量測設定（可能與本次 session 不同，例如沿用前次基準）
        "sample_rate_hz": float(row_rate) if row_rate else None,
        "filter": _filter_dict(row_filter),
    } for (channel_no, muscle_name, base_rms, quality, action_type, serial, method,
           row_rate, row_filter) in rows]

    # 量測設定以基線列為優先；基線列沒有才退回 session 層
    rate = next((item["sample_rate_hz"] for item in payload if item["sample_rate_hz"]), None)
    filters = next((item["filter"] for item in payload if item["filter"]), None)
    # SID 以基線自己記的為優先（session_channel 對上傳檔只會是 "Imported CSV"）
    serials = {str(item["slot"]): item["sensor_serial"] for item in payload if item["sensor_serial"]}
    metadata = _baseline_metadata(rate or sample_rate_hz,
                                  json.dumps(filters, sort_keys=True, ensure_ascii=False)
                                  if filters else filter_version,
                                  serials or sids)
    return jsonify({"ok": True, "test_id": capture_id,
                    "created_at": created_at.isoformat() if created_at else "",
                    "metadata": metadata, "rows": payload, "count": len(payload)})


def _lookup_patient(patient_code: str):
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT patient_id, name, sex FROM patient WHERE patient_id = %s",
            (patient_code,),
        )
        row = cur.fetchone()
    return {"patient_id": row[0], "name": row[1], "gender": row[2]} if row else None


def _existing_capture(capture_id: str):
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT capture_id, state FROM session WHERE capture_id = %s", (capture_id,))
        return cur.fetchone()


@api_bp.post("/uploads")
@auth.token_required
def upload():
    patient_code = (request.form.get("patient_code") or "").strip()
    capture_id = (request.form.get("capture_id") or "").strip() or None
    if not patient_code:
        return jsonify({"ok": False, "error": "缺少 patient_code。"}), 400
    # capture_id 會成為受控目錄名稱，只收安全字元
    if capture_id and not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", capture_id):
        return jsonify({"ok": False, "error": "capture_id 只能用英數字與 . _ -（最多 120 字）。"}), 400

    patient = _lookup_patient(patient_code)
    if patient is None:
        return jsonify({"ok": False, "error": f"找不到病人 {patient_code}，請先在網站建立。"}), 404

    # 冪等：同一個 capture_id 已上傳過就直接回報，不重複入庫
    if capture_id:
        existing = _existing_capture(capture_id)
        if existing:
            return jsonify({"ok": True, "status": "exists", "capture_id": existing[0],
                            "state": existing[1]}), 200

    action_type = (request.form.get("action_type") or "").strip() or None
    try:
        baselines = _incoming_baselines(request.form.get("baselines"))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    uploads = {kind: request.files.get(kind) for kind in KINDS}
    uploads = {kind: f for kind, f in uploads.items() if f and f.filename}
    if not uploads:
        return jsonify({"ok": False, "error": "沒有收到任何 CSV 檔。"}), 400
    bad = [f.filename for f in uploads.values() if Path(f.filename).suffix.lower() != ".csv"]
    if bad:
        return jsonify({"ok": False, "error": f"只接受 .csv：{bad}"}), 400

    try:
        with temporary_files() as temp_path:
            paths = {}
            for kind, file in uploads.items():
                path = temp_path(f"{kind}_{Path(file.filename).name}")
                file.save(path)
                paths[kind] = path
            subject = {"patientId": patient["patient_id"], "name": patient["name"],
                       "gender": patient["gender"]}
            recording = (import_emg_csv(paths["emg"], loadMappings(ROOT / "sensor_mapping.json"),
                                        subject, baselines)
                         if "emg" in paths else new_session(subject, baselines))
            if "pedal" in paths:
                attach_pedal_csv(recording, paths["pedal"])
            if "trainer" in paths:
                with paths["trainer"].open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    if "time_seconds" not in (reader.fieldnames or []):
                        raise ValueError("訓練器 CSV 必須含有 time_seconds 欄位。")
                    for row in reader:
                        point = {key: (float(value) if value else None) for key, value in row.items()}
                        add_point(recording, "trainer", {"time_s": point.pop("time_seconds"), **point})
            recording["raw_files"] = {kind: uploads[kind].filename for kind in uploads}
            files = {kind: (uploads[kind].filename, path.read_bytes()) for kind, path in paths.items()}
            identifier = _save(recording, files, source="qt-upload", capture_id=capture_id,
                               action_type=action_type)
    except (ValueError, OSError, TypeError, OverflowError) as exc:
        auth.audit("upload_failed", target=capture_id or patient_code, detail=str(exc)[:300])
        return jsonify({"ok": False, "error": f"入庫失敗：{exc}"}), 400

    auth.audit("upload", target=identifier,
               detail=f"patient={patient_code} kinds={sorted(uploads)}")
    return jsonify({"ok": True, "status": "stored", "capture_id": identifier,
                    "patient_code": patient_code, "kinds": sorted(uploads)}), 201
