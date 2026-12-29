"""影片路由：上傳與播放、背景影片分析、EMG 對齊與骨架影片。"""
from __future__ import annotations

import json
import hashlib
import logging
import math
from pathlib import Path
from uuid import uuid4

from flask import abort, flash, jsonify, redirect, request, send_file, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.blueprints.analysis import analysis_bp
from modules.blueprints.analysis.emg.importers import emg_channel_sides
from modules.common import file_sha256
from modules.services import analysis_cache, pg, video_jobs, video_store
from modules.services.normalized_sessions import channels as session_channels
from modules.services.normalized_sessions import exists as session_exists
from modules.services.normalized_sessions import session_pk, source_paths, source_sha256

logger = logging.getLogger(__name__)


def _overlay_rows(result: dict) -> list:
    """使用原骨架影片相同的週期角度換算，並保留分析區間以外的空值。"""
    import numpy as np
    from .cycle_emg import cycle_angles

    rows = [[row[0], row[2], None] for row in result.get("rows", []) if len(row) > 2]
    if not rows:
        return rows
    times = np.asarray([row[0] for row in rows], dtype=float)
    for start, end in result.get("cycles") or []:
        if end <= start:
            continue
        selected = np.flatnonzero((times >= start) & (times < end))
        if not len(selected):
            continue
        angles, _ = cycle_angles(times[selected], start, end, result.get("crank"))
        for index, angle in zip(selected, angles):
            rows[int(index)][2] = round(float(angle), 2)
    return rows


MAX_VIDEO_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024
ANALYSIS_KIND = "videos"   # 影片分析同時處理兩支影片，不屬於單一攝影機
VIDEO_UPLOAD_ENDPOINT = "analysis.upload_video"
SESSION_UPLOAD_ENDPOINT = "analysis.upload_session_data"


@analysis_bp.post("/sessions/<session_id>/data/upload")
def upload_session_data(session_id: str):
    from modules.blueprints.analysis.emg.importers import build_recording, selected_uploads
    from modules.blueprints.analysis.views import clear_session_caches
    from modules.services import normalized_sessions, patients

    found = normalized_sessions.load_session(session_id)
    if found is None:
        abort(404)
    destination = (url_for("patients.sessions") if request.form.get("return_to") == "sessions"
                   else url_for("analysis.session_detail", session_id=session_id))
    csvs = selected_uploads(request.files)
    videos = {slot: file for slot in video_store.SLOTS
              if (file := request.files.get(slot)) and file.filename}
    saved_csv = False
    release = None
    try:
        if not csvs and not videos:
            raise ValueError("請至少選擇一個 CSV 或影片檔案。")
        if set(csvs) - {"emg", "pedal", "trainer"} or any(
                Path(file.filename).suffix.lower() != ".csv" for file in csvs.values()):
            raise ValueError("資料欄位僅接受 EMG、踏板與阻力／訓練器 CSV。")
        if any(Path(file.filename).suffix.lower() not in video_store.ALLOWED_SUFFIXES for file in videos.values()):
            raise ValueError("影片格式不支援，請上傳 MP4／MOV 等常見影片檔。")
        recording, files = {}, {}
        if csvs:
            patient = patients.get_patient(found[0]["patient_id"])
            recording, files = build_recording(csvs, patient, found[1].get("baselines"))
        release = video_jobs.claim(session_id)
        if csvs:
            normalized_sessions.supplement(session_id, recording, files)
            saved_csv = True
            clear_session_caches()
        if videos:
            video_store.save_uploads(session_id, videos, release=release)
            release = None  # 背景轉檔完成後釋放。
    except (ValueError, OSError, TypeError, OverflowError) as exc:
        prefix = "CSV 已更新，但影片未完成上傳：" if saved_csv else "上傳失敗："
        flash(f"{prefix}{exc}", "danger")
    else:
        flash("已更新所選資料，未選檔案的項目保留原資料。" + ("影片正在背景轉檔。" if videos else ""), "success")
    finally:
        if release is not None:
            release()
    return redirect(destination)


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


def _video_emg(session_id: str, kind: str, video: dict, manual: float | None) -> None:
    """把影片的踩踏週期對齊 EMG，計算逐圈肌肉活化並存成週期報告；失敗時仍保留已偵測的週期。"""
    from .cycle_emg import analyze_video_cycle_emg, estimate_emg_anchor
    video = _with_crank(session_id, kind, video)
    cycles_only = {key: video.get(key) for key in ("cycles", "source_start_s", "source_end_s", "side", "crank",
                                                   "travel", "first_cycle_number")}

    def keep_cycles(alignment: dict) -> None:
        saved = video_store.load_slot_cycle_report(session_id, kind) or {}
        saved_video = saved.get("video") or {}
        same_cycles = all(saved_video.get(key) == cycles_only[key] for key in ("cycles", "side"))
        # 舊版報告重算時若已無法對齊，要存下結果，否則每次開頁都會再排一次。
        reusable = saved.get("profiles") or saved.get("stale") and alignment.get("anchor_s") is not None
        if not (same_cycles and reusable):
            video_store.save_cycle_report(session_id, kind, {"video": cycles_only, "alignment": alignment})

    with source_paths(session_id, "emg", "pedal", "trainer") as paths:
        if "emg" not in paths:
            return keep_cycles({})
        alignment = estimate_emg_anchor(
            paths["emg"], video, paths.get("pedal"), paths.get("trainer"))
        if manual is not None:
            alignment = {**alignment, "state": "aligned", "anchor_s": manual, "method": "manual",
                         "confidence": "user", "auto_anchor_s": alignment.get("anchor_s"),
                         "reason": "使用手動設定的影片時間。"}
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


def enqueue_job(session_id: str, kind: str, parameters: tuple):
    """送出背景作業，回傳含進度查詢網址的 JSON。"""
    try:
        job = video_jobs.enqueue(session_id, kind, parameters)
    except video_jobs.BusyError as exc:
        return jsonify(error=str(exc)), 409
    except video_jobs.QueueFullError as exc:
        return jsonify(error=str(exc)), 429
    except video_jobs.QueueUnavailableError as exc:
        return jsonify(error=str(exc)), 503
    status_url = url_for("analysis.analysis_job_status", session_id=session_id, kind=kind, job_id=job["id"])
    return jsonify({**job, "status_url": status_url}), 202


@analysis_bp.get("/sessions/<session_id>/analysis-jobs/<kind>/<job_id>")
def analysis_job_status(session_id: str, kind: str, job_id: str):
    job = video_jobs.status(session_id, kind, job_id)
    if job is None:
        return jsonify(error="找不到這次作業，伺服器可能已重新啟動。"), 404
    response = jsonify(job)
    response.headers["Cache-Control"] = "no-store"
    return response


@analysis_bp.get("/sessions/<session_id>/analysis-jobs/active")
def active_analysis_job(session_id: str):
    if not session_exists(session_id):
        abort(404)
    job = video_jobs.active_job(session_id)
    if job:
        job["status_url"] = url_for("analysis.analysis_job_status", session_id=session_id,
                                    kind=job["kind"], job_id=job["id"])
    response = jsonify(job=job)
    response.headers["Cache-Control"] = "no-store"
    return response


@analysis_bp.post("/sessions/<session_id>/video-analysis")
def analyze_videos(session_id: str):
    """送出這筆測試的影片分析；restore=1 時只重新產生遺失的骨架影片。"""
    if not session_exists(session_id) or not any(video_store.has_video(session_id, slot) for slot in video_store.SLOTS):
        abort(404)
    return enqueue_job(session_id, ANALYSIS_KIND, ("restore" if request.form.get("restore") == "1" else "pose",))


@video_jobs.handler("pose")
def _analyze_videos(session_id, _kind, stage):
    """辨識兩支影片，再依序更新骨架影片、逐圈 EMG 與肌群報告。"""
    from .analysis import analyze

    paths = {slot: path for slot in video_store.SLOTS if (path := video_store.get_web_path(session_id, slot))}
    if not paths:
        raise ValueError("找不到可分析的影片。")
    stage("pose")
    slot, result = analyze(paths, lambda fraction: stage("pose", fraction))
    previous = video_store.load_video_analysis(session_id, slot) or {}
    stage("render")
    result["skeleton_error"] = _render_skeleton(session_id, slot, paths[slot], result, progress=stage)
    video_store.save_video_analysis(session_id, slot, result)
    if not result["skeleton_error"]:
        video_store.prune_skeletons(session_id, slot,
                                    keep={result["skeleton_revision"], previous.get("skeleton_revision")})
    for other in paths.keys() - {slot}:  # 舊版可能曾把正面影片當成側面分析
        video_store.clear_results(session_id, other)
    front = result.get("front") or {}
    if front.get("slot") in paths:
        result["front_skeleton_error"] = _render_front_skeleton(session_id, front["slot"], paths[front["slot"]], result)
        video_store.save_video_analysis(session_id, slot, result)
    stage("emg")
    try:
        _video_emg(session_id, slot, result, None)
    except (KeyError, ValueError, OSError) as exc:
        logger.warning("Video EMG failed for %s (%s): %s", session_id, slot, exc)
    _update_muscle_report(session_id, stage)


def _update_muscle_report(session_id: str, stage) -> None:
    """肌群報告使用同一份踩踏角度與對時結果，所以一起更新；無法計算時仍保留影片分析。"""
    from modules.blueprints.analysis.muscle_report import engine
    try:
        engine.build(session_id, stage)
    except ValueError as exc:
        logger.info("Muscle report skipped for %s: %s", session_id, exc)
    except Exception:
        logger.exception("Muscle report failed for %s", session_id)


@video_jobs.handler("restore")
def _restore_skeleton(session_id, _kind, stage):
    slot, result = video_store.latest_video_analysis(session_id) or (None, {})
    if not result.get("rows"):
        raise ValueError("這支影片沒有可用的骨架分析，請重新分析。")
    from .analysis import analyzed_front, pose_track, right_crank
    from .people import detect
    from .stability import find_front_rider
    front = analyzed_front(session_id, result)
    if front and front["slot"] not in result.get("poses", {}) and not result.get("front_pose_checked"):
        stage("pose")
        path = video_store.get_web_path(session_id, front["slot"])
        try:
            clip = detect(path)
            rider = find_front_rider(clip, right_crank(result, clip.times + front["lag_s"]))
            if rider is not None:
                result.setdefault("poses", {})[front["slot"]] = pose_track(path, clip, rider)
        except ValueError as exc:
            logger.warning("正面骨架補建失敗 %s：%s", session_id, exc)
        result["front_pose_checked"] = True
    revision = result.get("skeleton_revision")
    if (not video_store.get_skeleton_path(session_id, slot, revision) or result.get("skeleton_error")
            or result.get("skeleton_start_s") != 0 or result.get("skeleton_style") != "white-v1"):
        stage("render")
        error = _render_skeleton(session_id, slot, video_store.get_web_path(session_id, slot), result)
        if error:
            raise ValueError(error)
        result["skeleton_error"] = None
    front_revision = result.get("front_skeleton_revision")
    if front and (not video_store.get_skeleton_path(session_id, front["slot"], front_revision)
                  or result.get("front_skeleton_style") != "white-v1"):
        stage("render")
        error = _render_front_skeleton(session_id, front["slot"], video_store.get_web_path(session_id, front["slot"]), result)
        if error:
            result["front_skeleton_error"] = error
        else:
            result["front_skeleton_error"] = None
    video_store.save_video_analysis(session_id, slot, result)
    video_store.prune_skeletons(session_id, slot, keep={result["skeleton_revision"], revision})


@video_jobs.handler("upgrade-emg")
def _upgrade_report(session_id, kind, stage):
    current = video_store.load_slot_cycle_report(session_id, kind) or {}
    alignment = current.get("alignment") or {}
    if not current.get("stale") or alignment.get("anchor_s") is None:
        return
    stage("emg")
    # 手動輸入的秒數保留；自動對齊的結果以目前的方法重新計算。
    manual = alignment["anchor_s"] if alignment.get("method") == "manual" else None
    _video_emg(session_id, kind, current["video"], manual)


def refresh_stale_reports(session_id: str) -> bool:
    """分析方法改版後，在背景更新已儲存的逐圈分析。"""
    queued = False
    for kind in video_store.SLOTS:
        report = video_store.load_slot_cycle_report(session_id, kind) or {}
        alignment = report.get("alignment") or {}
        if not report.get("stale") or alignment.get("anchor_s") is None or not (report.get("video") or {}).get("cycles"):
            continue
        try:
            video_jobs.enqueue(session_id, kind, ("upgrade-emg",))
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
        render_skeleton_video(source_video, {**result, "render_slot": kind}, target, progress=progress)
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        logger.warning("骨架影片產生失敗 %s (%s)：%s", session_id, kind, exc)
        return "無法產生骨架影片，請稍後重新分析。"
    _record_skeleton_file(session_id, kind, target)
    result["skeleton_revision"] = revision
    result["skeleton_start_s"] = 0
    result["skeleton_style"] = "white-v1"
    return None


def _render_front_skeleton(session_id: str, kind: str, source_video, result: dict) -> str | None:
    from .render_skeleton import render_front_skeleton
    revision = uuid4().hex
    target = video_store.skeleton_path(session_id, kind, revision)
    try:
        render_front_skeleton(source_video, (result.get("poses") or {}).get(kind, {}).get("rows") or [], target)
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        logger.warning("正面骨架影片產生失敗 %s (%s)：%s", session_id, kind, exc)
        return str(exc)
    result["front_skeleton_revision"] = revision
    result["front_skeleton_style"] = "white-v1"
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


@analysis_bp.get("/sessions/<session_id>/video-analysis")
def saved_video_analysis(session_id: str):
    """回傳上次的分析結果；EMG 檔案更換過時要求重新分析。"""
    from .analysis import analyzed_front, saved_stability, saved_pose_tracks

    if not session_exists(session_id):
        abort(404)
    slot, result = video_store.latest_video_analysis(session_id) or (None, None)
    if result is None:
        return jsonify(error="這筆測試的影片尚未分析。"), 404
    report = video_store.load_slot_cycle_report(session_id, slot) or {}
    report_video = report.get("video") or {}
    same_cycles = report_video.get("cycles") == result.get("cycles") and (
        report_video.get("side") or "R") == (result.get("side") or "R")
    alignment = (report.get("alignment") or {}) if same_cycles else {}
    emg_sha = report.get("emg_sha256")
    if same_cycles and emg_sha and emg_sha != source_sha256(session_id, "emg"):
        alignment = {**alignment, "anchor_s": None, "reason": "EMG 檔案已更換，請重新分析影片。"}
    front = analyzed_front(session_id, result)
    skeleton_url = _skeleton_url(session_id, slot, result)
    front_revision = result.get("front_skeleton_revision")
    front_path = video_store.get_skeleton_path(session_id, front["slot"], front_revision) if front and front_revision else None
    front_skeleton_url = url_for("analysis.watch_skeleton", session_id=session_id, kind=front["slot"], revision=front_revision) if front_path else None
    # 快取純數據；影片 URL 每次依目前檔案路徑產生，不快取影片內容。
    signature = hashlib.sha256(json.dumps(["video-charts-v1", result.get("analysis_id"),
        result.get("saved_at"), analysis_cache.video_signature(session_id)], sort_keys=True).encode()).hexdigest()
    charts = analysis_cache.chart_data(session_id, "video", signature, lambda: {
        "stability": saved_stability(session_id, result),
        "poses": saved_pose_tracks(session_id, slot, result), "overlay_rows": _overlay_rows(result)})
    poses = charts["poses"]
    needs_front_pose = bool(front and front["slot"] not in poses and not result.get("front_pose_checked"))
    needs_front_video = bool(front and (not front_path or result.get("front_skeleton_style") != "white-v1")
                             and not result.get("front_skeleton_error") and front["slot"] in poses)
    needs_side_video = bool(not result.get("skeleton_error") and
                            (not skeleton_url or result.get("skeleton_start_s") != 0 or result.get("skeleton_style") != "white-v1"))
    hidden = {"crank", "travel", "analysis_id", "front", "stability", "poses", "front_pose_checked"}
    return jsonify({**{key: value for key, value in result.items() if key not in hidden},
                    "emg_alignment": alignment, "stability": charts["stability"], "side_video": _video_label(session_id, slot),
                    "front_video": _video_label(session_id, front["slot"]) if front else None,
                    "skeleton_url": skeleton_url,
                    "front_skeleton_url": front_skeleton_url,
                    "front_skeleton_slot": front["slot"] if front_path else None,
                    "skeleton_start_s": result.get("skeleton_start_s", result.get("source_start_s", 0)),
                    "poses": poses,
                    "overlay": {"slot": slot, "source_start_s": result.get("source_start_s", 0),
                                "cycles": result.get("cycles") or [], "crank": result.get("crank"),
                                "side": result.get("side"),
                                "rows": charts["overlay_rows"],
                                "first_cycle_number": result.get("first_cycle_number", 2)},
                    "can_restore_skeleton": bool(result.get("rows") and
                                                 (needs_front_pose or needs_front_video or needs_side_video))})


def _video_label(session_id: str, slot: str) -> str:
    return f"{video_store.view_slots(session_id).get(slot, video_store.SLOTS[slot])}：{video_store.download_name(session_id, slot)}"


@analysis_bp.post("/sessions/<session_id>/video/<kind>/emg-align")
def video_emg_align(session_id: str, kind: str):
    """重新對齊影片與 EMG，並更新逐圈分析。"""
    _require_slot(session_id, kind)
    try:
        manual = _manual_anchor()
    except ValueError as exc:
        return jsonify(error=str(exc)), 422
    return enqueue_job(session_id, kind, ("align", manual))


@video_jobs.handler("align")
def _align_emg(session_id, kind, stage, manual):
    video = video_store.load_video_analysis(session_id, kind)
    if not video or not video.get("cycles"):
        raise ValueError("請先分析這支影片的踩踏週期。")
    stage("emg")
    _video_emg(session_id, kind, video, manual)
    _update_muscle_report(session_id, stage)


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
