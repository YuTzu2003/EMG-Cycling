"""受測者管理與測試紀錄清單。"""
from __future__ import annotations

import re

from flask import Blueprint, abort, current_app, flash, make_response, redirect, render_template, request, url_for

from modules.blueprints.analysis.views import clear_session_caches
from modules.common import duration_label
from modules.services import patients as patient_service
from modules.services.normalized_sessions import is_baseline_test, list_sessions

patient_bp = Blueprint("patients", __name__, template_folder="templates")


def _form_values() -> dict[str, str]:
    return {key: request.form.get(key, "") for key in ("name", "gender", "notes", "height_cm", "weight_kg")}


@patient_bp.route("/patients", methods=["GET", "POST"])
def patients():
    if request.method == "POST":
        try:
            patient_service.create_patient(request.form.get("patient_id", ""), **_form_values())
        except ValueError as exc:
            flash(str(exc), "danger")
        else:
            flash("受測者資料已儲存。", "success")
            return redirect(url_for("patients.patients"))
    return render_template("patients.html", patients=patient_service.list_patients())


@patient_bp.post("/patients/<patient_id>/edit")
def edit_patient(patient_id: str):
    try:
        patient_service.update_patient(patient_id, **_form_values())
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
        result = patient_service.delete_patient(patient_id)
    except Exception:
        current_app.logger.exception("Patient deletion failed")
        flash("刪除失敗，請檢查資料庫連線或本地檔案權限後再重試。", "danger")
        return redirect(url_for("patients.patients"))
    if result is None:
        abort(404)
    clear_session_caches()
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
    source_filter = {"csv": "upload"}.get(source_filter, source_filter)
    if source_filter not in {"qt", "upload"}:
        source_filter = ""
    records = list_sessions(patient_id or None)
    if source_filter:
        records = [row for row in records if row["source"] == source_filter]
    if search_query:
        needle = search_query.casefold()
        records = [row for row in records if any(needle in str(row.get(field) or "").casefold()
                                                 for field in ("name", "patient_id", "session_id", "started_at"))]
    for row in records:
        row["duration_label"] = duration_label(row.get("duration_seconds"))
        row["baseline_test"] = is_baseline_test(row["test_item"], row["baseline_count"])
        row["test_id_suffix"] = re.sub(r"[^A-Za-z0-9]", "", str(row.get("session_id") or ""))[-5:]
    response = make_response(render_template(
        "sessions.html",
        patients=patient_service.list_patients(),
        selected_patient=patient_id,
        search_query=search_query,
        source_filter=source_filter,
        upload_tests=list_sessions(),
        upload_test_id=request.args.get("test_id", "").strip(),
        sessions=records,
    ))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response
