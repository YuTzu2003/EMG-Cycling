"""受測者管理與測試紀錄清單。"""
from __future__ import annotations

import re

from flask import Blueprint, abort, current_app, flash, make_response, redirect, render_template, request, url_for

from modules.blueprints.analysis.views import clear_session_caches
from modules.common import duration_label
from modules.services import patients as patient_service
from modules.services import video_jobs, video_store
from modules.services.normalized_sessions import is_baseline_test, list_files, list_sessions

patient_bp = Blueprint("patients", __name__, template_folder="templates")


def _form_values() -> dict[str, str]:
    return {key: request.form.get(key, "") for key in ("name", "gender", "notes", "height_cm", "weight_kg")}


def _job_overrides_saved(job, saved) -> bool:
    """執行中作業優先於階段性結果；已結束作業則比對結束時間。"""
    if not job:
        return False
    if job["state"] in {"queued", "running"} or not saved:
        return True
    return (job.get("finished_at") or job.get("created_at") or 0) >= (saved[1].get("saved_at") or 0)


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
    latest_jobs = {}
    for job in video_jobs.recent(1000):
        latest_jobs.setdefault(job["session_id"], job)
    for row in records:
        row["duration_label"] = duration_label(row.get("duration_seconds"))
        row["baseline_test"] = is_baseline_test(row["test_item"], row["baseline_count"])
        saved = video_store.latest_video_analysis(row["session_id"]) if not row["baseline_test"] else None
        job = latest_jobs.get(row["session_id"])
        recent_job = _job_overrides_saved(job, saved)
        videos = video_store.present(row["session_id"])
        row["has_video"] = bool(videos)
        row["analysis_job"] = ({**job, "status_url": url_for(
            "analysis.analysis_job_status", session_id=row["session_id"], kind=job["kind"], job_id=job["id"])}
            if recent_job and job["state"] in {"queued", "running"} and videos else None)
        data_ready = any(row.get(key) for key in ("emg_count", "pedal_count", "trainer_count"))
        row["video_status"] = ("baseline" if row["baseline_test"] else
                               ("done" if data_ready else "pending") if not videos else
                               "processing" if recent_job and job["state"] in {"queued", "running"} else
                               "error" if recent_job and job["state"] == "error" else
                               "done" if saved else "pending")
        row["video_slots"] = video_store.view_slots(row["session_id"], videos)
        files = {item["kind"]: item["filename"] for item in list_files(row["session_id"])}
        row["existing_uploads"] = {}
        for kind, count in (("emg", "emg_count"), ("pedal", "pedal_count"), ("trainer", "trainer_count")):
            row["existing_uploads"][kind] = files.get(kind) or ("已有資料" if row.get(count) else "僅有基準值" if kind == "emg" and row["baseline_test"] and row.get("baseline_count") else "尚未上傳")
        for slot, label in row["video_slots"].items():
            video = videos.get(slot, {})
            state = video.get("state")
            row["existing_uploads"][label] = (f'{video.get("name") or "影片"}（轉檔中）' if state == "processing" else
                                                f'{video.get("name") or "影片"}（轉檔失敗）' if state == "error" else
                                                video.get("name") or "尚未上傳")
        row["side_video_state"] = next((videos.get(slot, {}).get("state", "missing")
                                         for slot, label in row["video_slots"].items() if label == "側面"), "missing")
        row["missing_data"] = []
        for field, label in (("emg_count", "EMG"), ("pedal_count", "踏板"), ("trainer_count", "阻力／訓練器")):
            kind = {"emg_count": "emg", "pedal_count": "pedal", "trainer_count": "trainer"}[field]
            if not row.get(field) and not files.get(kind) and not (field == "emg_count" and row["baseline_test"] and row.get("baseline_count")):
                row["missing_data"].append(label)
        for slot, label in row["video_slots"].items():
            if videos.get(slot, {}).get("state") not in {"ready", "processing"}:
                row["missing_data"].append(f"{label}影片")
        row["data_status"] = [
            ("EMG", "有資料" if row.get("emg_count") or files.get("emg") else "僅基準值" if row["baseline_test"] and row.get("baseline_count") else "缺少"),
            ("踏板", "有資料" if row.get("pedal_count") or files.get("pedal") else "缺少"),
            ("訓練器", "有資料" if row.get("trainer_count") or files.get("trainer") else "缺少"),
        ]
        for slot, label in row["video_slots"].items():
            state = videos.get(slot, {}).get("state")
            row["data_status"].append((f"{label}影片", {"ready": "有資料", "processing": "轉檔中", "error": "轉檔失敗"}.get(state, "缺少")))
        row["test_id_suffix"] = re.sub(r"[^A-Za-z0-9]", "", str(row.get("session_id") or ""))[-5:]
    record_type = request.args.get("record_type", "formal")
    if record_type not in {"formal", "baseline"}:
        record_type = "formal"
    record_counts = {"formal": sum(not row["baseline_test"] for row in records),
                     "baseline": sum(row["baseline_test"] for row in records)}
    records = [row for row in records if row["baseline_test"] == (record_type == "baseline")]
    response = make_response(render_template(
        "sessions.html",
        patients=patient_service.list_patients(),
        selected_patient=patient_id,
        search_query=search_query,
        source_filter=source_filter,
        record_type=record_type,
        record_counts=record_counts,
        upload_tests=list_sessions(),
        upload_test_id=request.args.get("test_id", "").strip(),
        sessions=records,
    ))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response
