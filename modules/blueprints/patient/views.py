"""Patient registration and testing-record routes."""
from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from zoneinfo import ZoneInfo

from flask import Blueprint, abort, current_app, flash, make_response, redirect, render_template, request, url_for

from modules.blueprints.analysis.views import _list_sessions as _list_analysis_sessions
from modules.services.pg import connect as _connection
from modules.services.patient_deletion import delete_patient as _delete_patient
from modules.blueprints.analysis.views import _clear_session_cache




patient_bp = Blueprint("patients", __name__, template_folder="templates")


def _rows(cursor, values): return [dict(zip([column[0] for column in cursor.description], row)) for row in values]


def _duration_label(value):
    try:
        seconds = float(value)
    except (TypeError, ValueError):
        return "未記錄"
    if not math.isfinite(seconds) or seconds < 0:
        return "未記錄"
    minutes, remaining = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} 小時 {minutes:02d} 分 {remaining:02d} 秒"
    if minutes:
        return f"{minutes} 分 {remaining:02d} 秒"
    return f"{remaining} 秒"

def _list_patients():
    with _connection() as db:
        cursor=db.cursor(); cursor.execute("SELECT patient_id AS patient_id, name, sex AS gender, notes, height_cm, weight_kg FROM patient ORDER BY name, patient_id"); return _rows(cursor, cursor.fetchall())

def _measurement(value, label):
    if not (value or "").strip():
        raise ValueError(f"{label}為必填欄位。")
    try:
        number = Decimal(value.strip())
    except InvalidOperation:
        raise ValueError(f"{label}請輸入有效數值。") from None
    if not number.is_finite() or number <= 0 or number > Decimal('999.99') or number.as_tuple().exponent < -2:
        raise ValueError(f"{label}須大於 0，最多 999.99，並以兩位小數為限。")
    return number


def _save_patient(patient_id, name, gender="未指定", notes="", height_cm="", weight_kg=""):
    patient_id, name=patient_id.strip(), name.strip()
    if not patient_id or not name: raise ValueError("受測者編號與姓名不可空白。")
    if gender not in {"男性", "女性", "其他"}:
        raise ValueError("請選擇性別。")
    with _connection() as db:
        cursor=db.cursor()
        cursor.execute("""INSERT INTO patient (patient_id, name, sex, notes, height_cm, weight_kg) VALUES (%s,%s,%s,%s,%s,%s)
            ON CONFLICT (patient_id) DO NOTHING RETURNING patient_id""",
            (patient_id, name, gender, notes.strip()[:1000], _measurement(height_cm, '身高'), _measurement(weight_kg, '體重')))
        if cursor.fetchone() is None:
            raise ValueError("此受測者編號已存在，請使用其他編號，或編輯既有資料。")
        db.commit()

@patient_bp.route("/patients", methods=["GET", "POST"])
def patients():
    if request.method == "POST":
        try:
            _save_patient(
                request.form.get("patient_id", ""),
                request.form.get("name", ""),
                request.form.get("gender", "未指定"),
                request.form.get("notes", ""),
                request.form.get("height_cm", ""),
                request.form.get("weight_kg", ""),
            )
        except ValueError as exc:
            flash(str(exc), "danger")
        else:
            flash("受測者資料已儲存。", "success")
            return redirect(url_for("patients.patients"))
    return render_template("patients.html", patients=_list_patients())


def _update_patient(patient_id, name, gender, notes, height_cm="", weight_kg=""):
    name, notes = name.strip(), notes.strip()
    if not name or len(name) > 100:
        raise ValueError("姓名不可空白，且最多 100 字。")
    if gender not in {"男性", "女性", "其他"}:
        raise ValueError("請選擇有效的性別。")
    if len(notes) > 1000:
        raise ValueError("備註最多 1000 字。")
    with _connection() as db:
        cursor = db.cursor()
        try:
            cursor.execute("UPDATE patient SET name=%s, sex=%s, notes=%s, height_cm=%s, weight_kg=%s WHERE patient_id=%s",
                           (name, gender, notes, _measurement(height_cm, '身高'), _measurement(weight_kg, '體重'), patient_id))
            if cursor.rowcount == 0:
                raise LookupError("此受測者已不存在，請重新整理清單。")
            db.commit()
        except Exception:
            db.rollback()
            raise


@patient_bp.post("/patients/<patient_id>/edit")
def edit_patient(patient_id: str):
    try:
        _update_patient(patient_id, request.form.get("name", ""), request.form.get("gender", "未指定"),
                        request.form.get("notes", ""), request.form.get("height_cm", ""), request.form.get("weight_kg", ""))
    except (ValueError, LookupError) as exc:
        flash(str(exc), "warning")
    except Exception:
        current_app.logger.exception("Patient update failed")
        flash("受測者資料修改失敗，請稍後重試。", "danger")
    else:
        flash("受測者資料已更新。Qt 請按「重新載入受測者」取得最新資料。", "success")
    return redirect(url_for("patients.patients"))


@patient_bp.post("/patients/<patient_id>/delete")
def delete_patient(patient_id: str):
    try:
        result = _delete_patient(patient_id)
    except Exception:
        current_app.logger.exception("Patient deletion failed")
        flash("刪除失敗，請檢查資料庫連線或本地檔案權限後再重試。", "danger")
        return redirect(url_for("patients.patients"))
    if result is None:
        abort(404)
    # These in-memory caches can otherwise keep serving a deleted test.
    if result.test_ids:
        _clear_session_cache(result.test_ids[0])
    if result.warnings:
        for warning in result.warnings:
            current_app.logger.warning("Patient deletion: %s", warning)
        flash("受測者及資料庫內所有測試已刪除，但仍有本地檔案未清除，請檢查伺服器紀錄。網站無法清除 Qt 另外輸出的副本。", "warning")
    else:
        flash(f"受測者、{len(result.test_ids)} 筆測試與網站管理的本地原始檔、分析快取已永久刪除。", "success")
    return redirect(url_for("patients.patients"))


@patient_bp.get("/sessions")
def sessions():
    patient_id = request.args.get("patient_id", "").strip()
    search_query = request.args.get("q", "").strip()[:100]
    source_filter = request.args.get("source", "")
    if source_filter not in {"", "qt", "csv"}:
        source_filter = ""
    records = _list_analysis_sessions(patient_id or None)
    patient_record_count = len(records)
    if source_filter:
        records = [row for row in records if ("qt" if row["source"] == "qt" else "csv") == source_filter]
    if search_query:
        needle = search_query.casefold()
        records = [row for row in records if any(needle in str(row.get(field) or "").casefold()
                                                 for field in ("name", "patient_id", "session_id", "started_at"))]
    for row in records:
        row["duration_label"] = _duration_label(row.get("duration_seconds"))
        row["patient_id_suffix"] = re.sub(r"[^A-Za-z0-9]", "", str(row.get("patient_id") or ""))[-5:]
        if row.get("started_at"):
            try:
                value = datetime.fromisoformat(row["started_at"].replace("Z", "+00:00"))
                row["started_at"] = (value if value.tzinfo else value.replace(tzinfo=timezone.utc)).astimezone(ZoneInfo("Asia/Taipei")).isoformat(timespec="seconds")
            except ValueError:
                row["started_at"] = ""
    response = make_response(render_template(
        "sessions.html",
        patients=_list_patients(),
        selected_patient=patient_id,
        search_query=search_query,
        source_filter=source_filter,
        patient_record_count=patient_record_count,
        upload_tests=_list_analysis_sessions(),
        upload_test_id=request.args.get("test_id", "").strip(),
        sessions=records,
    ))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response




__all__ = ["patient_bp"]
