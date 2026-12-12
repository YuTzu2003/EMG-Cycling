"""影片路由：上傳與播放、背景姿態分析、EMG 對齊與骨架影片。"""
from __future__ import annotations

import json
import logging
import math
from uuid import uuid4

from flask import abort, flash, jsonify, redirect, request, send_file, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.blueprints.analysis import analysis_bp
from modules.blueprints.analysis.emg.importers import emg_channel_sides
from modules.common import file_sha256
from modules.services import pg, video_jobs, video_store
from modules.services.normalized_sessions import channels as session_channels
from modules.services.normalized_sessions import exists as session_exists
from modules.services.normalized_sessions import session_pk, source_paths, source_sha256

logger = logging.getLogger(__name__)


MAX_VIDEO_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024
VIDEO_UPLOAD_ENDPOINT = "analysis.upload_video"


def _require_slot(session_id: str, kind: str) -> None:
    if kind not in video_store.SLOTS or not session_exists(session_id):
        abort(404)


def _stream_mp4(path):
    if path is None:
        abort(404)
    response = send_file(path, mimetype="video/mp4", conditional=True, as_attachment=False)
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@analysis_bp.get("/sessions/<session_id>/video/<kind>")
def watch_video(session_id: str, kind: str):
    _require_slot(session_id, kind)
    return _stream_mp4(video_store.get_web_path(session_id, kind))


@analysis_bp.get("/sessions/<session_id>/video/<kind>/skeleton")
def watch_skeleton(session_id: str, kind: str):
    _require_slot(session_id, kind)
    return _stream_mp4(video_store.get_skeleton_path(session_id, kind, request.args.get("revision")))


@analysis_bp.get("/sessions/<session_id>/video/<kind>/download")
def download_video(session_id: str, kind: str):
    _require_slot(session_id, kind)
    path = video_store.get_web_path(session_id, kind)
    if path is None:
        abort(404)
    return send_file(path, mimetype="video/mp4", as_attachment=True,
                     download_name=video_store.download_name(session_id, kind))


@analysis_bp.post("/sessions/<session_id>/video/<kind>/upload")
def upload_video(session_id: str, kind: str):
    _require_slot(session_id, kind)
    file = request.files.get("video")
    try:
        if not file or not file.filename:
            raise ValueError("請選擇要上傳的影片檔案。")
        info = video_store.save_upload(session_id, kind, file)
    except RequestEntityTooLarge:
        flash("影片檔案過大，超過單檔上限。", "danger")
    except ValueError as exc:
        flash(str(exc), "danger")
    else:
        flash(f"{info['label']}影片「{info['name']}」已上傳，正在背景轉檔，完成後即可播放。", "success")
    return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))


@analysis_bp.get("/sessions/<session_id>/video/<kind>/status")
def video_status(session_id: str, kind: str):
    _require_slot(session_id, kind)
    return jsonify(video_store.slot_status(session_id, kind) or {"slot": kind, "state": "empty"})


def _manual_anchor() -> float | None:
    value = request.form.get("anchor_s")
    if value in (None, ""):
        return None
    try:
        anchor = float(value)
    except ValueError:
        anchor = math.nan
    if not math.isfinite(anchor):
        raise ValueError("EMG 對齊秒數必須是有限的數字。")
    return anchor


def _with_crank(session_id: str, kind: str, video: dict) -> dict:
    if video.get("crank") is not None:
        return video
    from .joint_angles import crank_angle_track
    rows = video.get("rows")
    if rows is None:
        saved = video_store.load_video_analysis(session_id, kind) or {}
        rows = saved.get("rows") if saved.get("cycles") == video.get("cycles") else None
    return {**video, "crank": crank_angle_track(rows, video.get("cycles") or []) if rows else None}


def _video_emg(session_id: str, kind: str, video: dict, manual: float | None,
               *, saved_alignment: dict | None = None) -> None:
    """把影片的踩踏週期對齊 EMG，計算逐圈肌肉活化並存成週期報告；失敗時仍保留已偵測的週期。"""
    from .cycle_emg import analyze_video_cycle_emg, estimate_emg_anchor
    video = _with_crank(session_id, kind, video)
    cycles_only = {key: video.get(key) for key in ("cycles", "source_start_s", "source_end_s", "side", "crank",
                                                   "first_cycle_number")}

    def keep_cycles(alignment: dict) -> None:
        saved = video_store.load_slot_cycle_report(session_id, kind) or {}
        saved_video = saved.get("video") or {}
        same_cycles = all(saved_video.get(key) == cycles_only[key] for key in ("cycles", "side"))
        if not (same_cycles and (saved.get("profiles") or saved.get("stale"))):
            video_store.save_cycle_report(session_id, kind, {"video": cycles_only, "alignment": alignment})

    with source_paths(session_id, "emg", "pedal") as paths:
        if "emg" not in paths:
            return keep_cycles({})
        alignment = saved_alignment or estimate_emg_anchor(
            paths["emg"], video, video_store.capture_metadata(session_id, kind), paths.get("pedal"))
        if manual is not None:
            alignment = {**alignment, "state": "aligned", "anchor_s": manual, "method": "manual",
                         "confidence": "user", "auto_anchor_s": alignment.get("anchor_s"),
                         "reason": "使用手動輸入的對齊秒數。"}
        if alignment["anchor_s"] is None:
            return keep_cycles(alignment)
        try:
            metrics = analyze_video_cycle_emg(paths["emg"], video, alignment["anchor_s"],
                                              emg_channel_sides(paths["emg"], session_channels(session_id)))
        except (ValueError, OSError, KeyError) as exc:
            keep_cycles(alignment)
            raise ValueError(str(exc)) from exc
        emg_sha = file_sha256(paths["emg"])
    tables = {key: json.loads(metrics[key].to_json(orient="records")) for key in ("cycles", "profiles", "summary")}
    video_store.save_cycle_report(session_id, kind, {
        **tables, "sync": metrics["sync"], "settings": metrics["settings"], "alignment": alignment,
        "emg_sha256": emg_sha, "video": cycles_only})


def _enqueue(session_id, kind, parameters, work):
    try:
        job = video_jobs.enqueue(session_id, kind, parameters, work)
    except video_jobs.BusyError as exc:
        return jsonify(error=str(exc)), 409
    except video_jobs.QueueFullError as exc:
        return jsonify(error=str(exc)), 429
    job["status_url"] = url_for("analysis.video_analysis_status", session_id=session_id, kind=kind, job_id=job["id"])
    return jsonify(job), 202


@analysis_bp.get("/sessions/<session_id>/video/<kind>/analysis-jobs/<job_id>")
def video_analysis_status(session_id: str, kind: str, job_id: str):
    job = video_jobs.status(session_id, kind, job_id)
    if job is None:
        return jsonify(error="找不到這次作業，伺服器可能已重新啟動。"), 404
    response = jsonify(job)
    response.headers["Cache-Control"] = "no-store"
    return response


@analysis_bp.post("/sessions/<session_id>/video/<kind>/joint-angles")
def video_joint_angles(session_id: str, kind: str):
    """送出背景姿勢分析；restore=1 時只重新產生遺失的骨架影片。"""
    _require_slot(session_id, kind)
    if video_store.get_web_path(session_id, kind) is None:
        abort(404)
    if request.form.get("restore") == "1":
        return _enqueue(session_id, kind, ("restore",),
                        lambda stage: _restore_skeleton(session_id, kind, stage))
    try:
        manual = _manual_anchor()
        roi = {key: float(request.form[f"roi_{key}"]) for key in ("x", "y", "w", "h")}
        side = request.form.get("side", "R")
        if side not in {"L", "R"} or not all(0 <= value <= 1 for value in roi.values()):
            raise ValueError("請確認分析側別與框選範圍。")
        if roi["w"] < .04 or roi["h"] < .04 or roi["x"] + roi["w"] > 1.0001 or roi["y"] + roi["h"] > 1.0001:
            raise ValueError("請重新框選病人。")
    except (KeyError, ValueError) as exc:
        return jsonify(error=str(exc)), 422

    def work(stage):
        from .joint_angles import analyze_video_angles

        path = video_store.get_web_path(session_id, kind)
        if path is None:
            raise ValueError("找不到可分析的影片。")
        stage("pose")
        result = analyze_video_angles(path, side, roi=roi, progress=lambda value: stage('pose', value))
        previous = video_store.load_video_analysis(session_id, kind) or {}
        stage("render")
        result["skeleton_error"] = _render_skeleton(session_id, kind, path, result, progress=stage)
        video_store.save_video_analysis(session_id, kind, result)
        if not result["skeleton_error"]:
            video_store.prune_skeletons(session_id, kind,
                                        keep={result["skeleton_revision"], previous.get("skeleton_revision")})
        stage("emg")
        try:
            _video_emg(session_id, kind, result, manual)
        except (KeyError, ValueError, OSError) as exc:
            logger.warning("Video EMG failed for %s (%s): %s", session_id, kind, exc)

    return _enqueue(session_id, kind, ("pose", side, manual, *roi.values()), work)


def _restore_skeleton(session_id, kind, stage):
    result = video_store.load_video_analysis(session_id, kind)
    path = video_store.get_web_path(session_id, kind)
    if not result or not result.get("rows") or path is None:
        raise ValueError("這支影片沒有可用的骨架分析，請重新分析。")
    revision = result.get("skeleton_revision")
    if video_store.get_skeleton_path(session_id, kind, revision) and not result.get("skeleton_error"):
        return
    stage("render")
    error = _render_skeleton(session_id, kind, path, result)
    if error:
        raise ValueError(error)
    result["skeleton_error"] = None
    video_store.save_video_analysis(session_id, kind, result)
    video_store.prune_skeletons(session_id, kind, keep={result["skeleton_revision"], revision})


def refresh_stale_reports(session_id: str) -> bool:
    """分析方法改版後，在背景更新已儲存的逐圈分析。"""
    queued = False
    for kind in video_store.SLOTS:
        report = video_store.load_slot_cycle_report(session_id, kind) or {}
        alignment = report.get("alignment") or {}
        if not report.get("stale") or alignment.get("anchor_s") is None or not (report.get("video") or {}).get("cycles"):
            continue
        def work(stage, slot=kind):
            current = video_store.load_slot_cycle_report(session_id, slot) or {}
            current_alignment = current.get("alignment") or {}
            if not current.get("stale") or current_alignment.get("anchor_s") is None:
                return
            stage("emg")
            saved_sha = current.get("emg_sha256")
            saved_alignment = current_alignment if saved_sha and saved_sha == source_sha256(session_id, "emg") else None
            manual = None
            if saved_alignment is None and current_alignment.get("method") == "manual":
                manual = current_alignment["anchor_s"]
            _video_emg(session_id, slot, current["video"], manual, saved_alignment=saved_alignment)

        try:
            video_jobs.enqueue(session_id, kind, ("upgrade-emg",), work)
            queued = True
        except (video_jobs.BusyError, video_jobs.QueueFullError):
            continue
    return queued


def _skeleton_url(session_id: str, kind: str, result: dict) -> str | None:
    """新版骨架影片以 revision 區分；舊版只有單一檔名，改用修改時間避免瀏覽器快取。"""
    revision = result.get("skeleton_revision")
    path = video_store.get_skeleton_path(session_id, kind, revision)
    if path is None or not revision and result.get("skeleton_error"):
        return None
    version = {"revision": revision} if revision else {"v": path.stat().st_mtime_ns}
    return url_for("analysis.watch_skeleton", session_id=session_id, kind=kind, **version)


def _render_skeleton(session_id: str, kind: str, source_video, result: dict, progress=None) -> str | None:
    from .render_skeleton import render_skeleton_video
    revision = uuid4().hex
    target = video_store.skeleton_path(session_id, kind, revision)
    try:
        render_skeleton_video(source_video, result, target, progress=progress)
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        logger.warning("骨架影片產生失敗 %s (%s)：%s", session_id, kind, exc)
        return "無法產生骨架影片，請稍後重新分析。"
    _record_skeleton_file(session_id, kind, target)
    result["skeleton_revision"] = revision
    return None


def _record_skeleton_file(session_id: str, kind: str, skeleton_file) -> None:
    try:
        sha = file_sha256(skeleton_file)
        size = skeleton_file.stat().st_size
        rel_path = f"{session_id}/videos/{skeleton_file.name}"
        with pg.connect() as conn, conn.cursor() as cur:
            pk = session_pk(cur, session_id)
            if pk is None:
                return
            cur.execute("UPDATE source_file SET is_current = FALSE WHERE session_id = %s AND kind = %s",
                        (pk, kind))
            cur.execute("SELECT COALESCE(MAX(revision), 0) + 1 FROM source_file WHERE session_id = %s AND kind = %s",
                        (pk, kind))
            revision = cur.fetchone()[0]
            cur.execute(
                """INSERT INTO source_file
                     (session_id, kind, original_filename, sha256, rel_path, byte_size, revision, is_current)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, TRUE)
                   ON CONFLICT (session_id, kind, sha256)
                   DO UPDATE SET is_current = TRUE, rel_path = EXCLUDED.rel_path,
                                 original_filename = EXCLUDED.original_filename""",
                (pk, kind, skeleton_file.name, sha, rel_path, size, revision))
    except Exception:
        logger.exception("寫入骨架影片的 source_file 紀錄失敗 %s (%s)", session_id, kind)


@analysis_bp.get("/sessions/<session_id>/video/<kind>/analysis")
def saved_video_analysis(session_id: str, kind: str):
    """回傳上次的分析結果；EMG 檔案更換過時要求重新分析。"""
    _require_slot(session_id, kind)
    result = video_store.load_video_analysis(session_id, kind)
    if result is None:
        return jsonify({"error": "這支影片尚未分析。"}), 404
    report = video_store.load_slot_cycle_report(session_id, kind) or {}
    report_video = report.get("video") or {}
    same_cycles = report_video.get("cycles") == result.get("cycles") and (
        report_video.get("side") or "R") == (result.get("side") or "R")
    result["emg_alignment"] = (report.get("alignment") or {}) if same_cycles else {}
    emg_sha = report.get("emg_sha256")
    if same_cycles and emg_sha and emg_sha != source_sha256(session_id, "emg"):
        result["emg_alignment"] = {**result["emg_alignment"], "anchor_s": None,
                                   "reason": "EMG 檔案已更換，請重新分析影片。"}
    skeleton_url = _skeleton_url(session_id, kind, result)
    if skeleton_url:
        result["skeleton_url"] = skeleton_url
    result["can_restore_skeleton"] = bool(result.get("rows") and not skeleton_url
                                         and not result.get("skeleton_error"))
    result.pop("crank", None)
    return jsonify(result)


@analysis_bp.post("/sessions/<session_id>/video/<kind>/emg-align")
def video_emg_align(session_id: str, kind: str):
    """重新對齊影片與 EMG，並更新逐圈分析。"""
    _require_slot(session_id, kind)
    try:
        manual = _manual_anchor()
    except ValueError as exc:
        return jsonify(error=str(exc)), 422

    def work(stage):
        video = video_store.load_video_analysis(session_id, kind)
        if not video or not video.get("cycles"):
            raise ValueError("請先分析這支影片的踩踏週期。")
        stage("emg")
        _video_emg(session_id, kind, video, manual)

    return _enqueue(session_id, kind, ("align", manual), work)


@analysis_bp.post("/sessions/<session_id>/video/<kind>/delete")
def delete_video(session_id: str, kind: str):
    _require_slot(session_id, kind)
    try:
        with video_jobs.edit(session_id):
            deleted = video_store.delete(session_id, kind)
    except video_jobs.BusyError as exc:
        flash(str(exc), "warning")
    else:
        if deleted:
            flash(f"{video_store.SLOTS[kind]}影片已刪除。", "success")
        elif video_store.has_video(session_id, kind):
            flash("影片目前無法刪除（可能正在播放），請稍後再試。", "danger")
        else:
            flash("找不到可刪除的影片。", "warning")
    return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))
