"""提供收集端程式使用的 API：受測者、基準值與 CSV 上傳，以 API 金鑰驗證。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from flask import Blueprint, g, jsonify, request

from modules.blueprints.analysis.emg.importers import build_recording, selected_uploads
from modules.common import format_local_time
from modules.services import auth, pg
from modules.services.normalized_sessions import save
from modules.services.patients import get_patient, list_patients

api_bp = Blueprint("api", __name__, url_prefix="/api/v1")


@api_bp.get("/ping")
@auth.token_required
def ping():
    return jsonify({"ok": True, "device": g.api_actor["label"], "user": g.api_actor["username"]})


@api_bp.get("/patients")
@auth.token_required
def patients():
    rows = [{"patient_code": item["patient_id"], "name": item["name"],
             "gender": item["gender"], "notes": item["notes"]} for item in list_patients()]
    return jsonify({"ok": True, "patients": rows, "count": len(rows)})


def _filter_dict(filter_version):
    if not filter_version:
        return None
    try:
        value = json.loads(filter_version)
    except (TypeError, ValueError):
        return None
    return value if isinstance(value, dict) and value else None


def _incoming_baselines(raw: str | None) -> dict:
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
            continue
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
    filters = _filter_dict(filter_version)
    if not sample_rate_hz or not filters or not sids:
        return None
    return {"sample_rate_hz": float(sample_rate_hz), "filter": filters, "sids": sids}


@api_bp.get("/baselines")
@auth.token_required
def baseline_sessions():
    patient_code = (request.args.get("patient_code") or "").strip()
    if not patient_code:
        return jsonify({"ok": False, "error": "缺少 patient_code。"}), 400
    try:
        limit = max(1, min(int(request.args.get("limit", 20)), 100))
    except (TypeError, ValueError):
        limit = 20

    if get_patient(patient_code) is None:
        return jsonify({"ok": False, "error": f"找不到病人 {patient_code}。"}), 404
    with pg.connect() as conn, conn.cursor() as cur:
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
            (patient_code, limit),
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
            "created_at": format_local_time(created_at),
            "action_type": protocol,
            "muscle_count": int(muscle_count),
            "metadata": _baseline_metadata(sample_rate_hz, filter_version,
                                           sids_by_session.get(session_id)),
        })
    return jsonify({"ok": True, "baselines": payload, "count": len(payload)})


@api_bp.get("/baselines/<path:capture_id>")
@auth.token_required
def baseline_rows(capture_id: str):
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
        "sample_rate_hz": float(row_rate) if row_rate else None,
        "filter": _filter_dict(row_filter),
    } for (channel_no, muscle_name, base_rms, quality, action_type, serial, method,
           row_rate, row_filter) in rows]

    rate = next((item["sample_rate_hz"] for item in payload if item["sample_rate_hz"]), None)
    filters = next((item["filter"] for item in payload if item["filter"]), None)
    serials = {str(item["slot"]): item["sensor_serial"] for item in payload if item["sensor_serial"]}
    metadata = _baseline_metadata(rate or sample_rate_hz,
                                  json.dumps(filters, sort_keys=True, ensure_ascii=False)
                                  if filters else filter_version,
                                  serials or sids)
    return jsonify({"ok": True, "test_id": capture_id,
                    "created_at": format_local_time(created_at),
                    "metadata": metadata, "rows": payload, "count": len(payload)})


@api_bp.post("/uploads")
@auth.token_required
def upload():
    """接收一次測試的 CSV 與基準值並入庫；相同 capture_id 重複上傳時直接回傳既有測試。"""
    patient_code = (request.form.get("patient_code") or "").strip()
    capture_id = (request.form.get("capture_id") or "").strip() or None
    if not patient_code:
        return jsonify({"ok": False, "error": "缺少 patient_code。"}), 400
    if capture_id and not re.fullmatch(r"[A-Za-z0-9._-]{1,120}", capture_id):
        return jsonify({"ok": False, "error": "capture_id 只能用英數字與 . _ -（最多 120 字）。"}), 400

    patient = get_patient(patient_code)
    if patient is None:
        return jsonify({"ok": False, "error": f"找不到病人 {patient_code}，請先在網站建立。"}), 404

    if capture_id:
        with pg.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT capture_id, state FROM session WHERE capture_id = %s", (capture_id,))
            existing = cur.fetchone()
        if existing:
            return jsonify({"ok": True, "status": "exists", "capture_id": existing[0],
                            "state": existing[1]}), 200

    action_type = (request.form.get("action_type") or "").strip() or None
    try:
        baselines = _incoming_baselines(request.form.get("baselines"))
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400

    uploads = selected_uploads(request.files)
    if not uploads:
        return jsonify({"ok": False, "error": "沒有收到任何 CSV 檔。"}), 400
    bad = [f.filename for f in uploads.values() if Path(f.filename).suffix.lower() != ".csv"]
    if bad:
        return jsonify({"ok": False, "error": f"只接受 .csv：{bad}"}), 400

    try:
        recording, files = build_recording(uploads, patient, baselines)
        identifier = save(recording, files, source="qt-upload", capture_id=capture_id, action_type=action_type)
    except (ValueError, OSError, TypeError, OverflowError) as exc:
        auth.audit("upload_failed", target=capture_id or patient_code, detail=str(exc)[:300])
        return jsonify({"ok": False, "error": f"入庫失敗：{exc}"}), 400

    auth.audit("upload", target=identifier,
               detail=f"patient={patient_code} kinds={sorted(uploads)}")
    return jsonify({"ok": True, "status": "stored", "capture_id": identifier,
                    "patient_code": patient_code, "kinds": sorted(uploads)}), 201
