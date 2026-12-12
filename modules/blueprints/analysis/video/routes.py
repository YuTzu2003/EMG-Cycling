"""Video endpoints of the analysis blueprint: playback, upload and cycle analysis.

Registered on ``analysis_bp`` (imported at the end of ``views.py``), so endpoint
names stay ``analysis.watch_video`` etc. and every ``url_for`` is unchanged.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
from uuid import uuid4

from flask import abort, flash, jsonify, redirect, request, send_file, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.services import video_jobs, video_store
from modules.services.normalized_sessions import channels as _session_channels, exists as session_exists, source_sha256
from modules.services.file_storage import temporary_files
from modules.blueprints.analysis.views import _emg_channel_sides, _get_file, analysis_bp

logger = logging.getLogger(__name__)


# A long GoPro recording can be many gigabytes. This high ceiling is applied
# ONLY to the video-upload endpoint, and it must be set in ``before_request``
# (see modules/blueprints/__init__.py) because the CSRF check reads — and thus
# parses and size-limits — the request body before this view runs. Flask 3.1's
# ``max_content_length = None`` would fall back to the global config, so an
# explicit integer is required. The global MAX_CONTENT_LENGTH that protects
# every other form stays unchanged. 64 GiB; raise if a session can exceed it.
MAX_VIDEO_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024
VIDEO_UPLOAD_ENDPOINT = "analysis.upload_video"


def _require_slot(session_id: str, kind: str) -> None:
    """404 unless ``kind`` is a known camera slot of an existing session."""
    if kind not in video_store.SLOTS or not session_exists(session_id):
        abort(404)


def _stream_mp4(path):
    """Serve an MP4 inline with HTTP Range support (needed by iOS Safari and for seeking)."""
    if path is None:
        abort(404)
    response = send_file(path, mimetype="video/mp4", conditional=True, as_attachment=False)
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@analysis_bp.get("/sessions/<session_id>/video/<kind>")
def watch_video(session_id: str, kind: str):
    """Stream a stored session video for in-page playback.

    ``conditional=True`` lets Werkzeug answer HTTP Range requests with 206
    partial content; iOS Safari refuses to play a video without it, and it also
    enables smooth seeking on Android and desktop browsers. The file is served
    inline and streamed from disk, so a multi-gigabyte recording is never loaded
    into memory.
    """
    _require_slot(session_id, kind)
    return _stream_mp4(video_store.get_web_path(session_id, kind))


@analysis_bp.get("/sessions/<session_id>/video/<kind>/skeleton")
def watch_skeleton(session_id: str, kind: str):
    """Stream the burned-skeleton analysis clip (the analysed range with the
    tracked leg, crank dial and HUD drawn in)."""
    _require_slot(session_id, kind)
    return _stream_mp4(video_store.get_skeleton_path(session_id, kind, request.args.get("revision")))


@analysis_bp.get("/sessions/<session_id>/video/<kind>/download")
def download_video(session_id: str, kind: str):
    """Download the playable MP4 under the user's uploaded filename."""
    _require_slot(session_id, kind)
    path = video_store.get_web_path(session_id, kind)
    if path is None:
        abort(404)
    return send_file(path, mimetype="video/mp4", as_attachment=True,
                     download_name=video_store.download_name(session_id, kind))


@analysis_bp.get("/sessions/<session_id>/video/<kind>/clip/<clip_id>")
def watch_analysis_clip(session_id: str, kind: str, clip_id: str):
    """Stream the bounded analysis clip; preserve browser range seeking."""
    if not session_exists(session_id):
        abort(404)
    return _stream_mp4(video_store.get_analysis_clip_path(session_id, kind, clip_id))


@analysis_bp.post("/sessions/<session_id>/video/<kind>/upload")
def upload_video(session_id: str, kind: str):
    """Supplementary upload: attach (or replace) one camera's video later.

    Stores a single playable file named after the uploaded file and transcodes
    it to a browser-playable copy. The large body limit for this endpoint is
    applied in ``before_request``; the global ``MAX_CONTENT_LENGTH`` guard on
    every other form stays unchanged.
    """
    _require_slot(session_id, kind)
    redirect_to = redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))
    file = request.files.get("video")
    try:
        if not file or not file.filename:
            raise ValueError("請選擇要上傳的影片檔案。")
        info = video_store.save_upload(session_id, kind, file)
    except RequestEntityTooLarge:
        flash("影片檔案過大，超過單檔上限。", "danger")
        return redirect_to
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect_to
    flash(f"{info['label']}影片「{info['name']}」已上傳，正在背景轉檔，完成後即可播放。", "success")
    return redirect_to


@analysis_bp.get("/sessions/<session_id>/video/<kind>/status")
def video_status(session_id: str, kind: str):
    """Report a slot's background-transcode state for the page to poll."""
    _require_slot(session_id, kind)
    status = video_store.slot_status(session_id, kind)
    return jsonify(status or {"slot": kind, "state": "empty"})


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
    """Make sure ``video`` carries the measured crank-angle track.

    Analyses saved before the track existed still hold their pose frames, so
    the track is rebuilt from them (same cycles only) instead of re-running YOLO.
    """
    if video.get("crank") is not None:
        return video
    from .joint_angles import crank_angle_track
    rows = video.get("rows")
    if rows is None:
        saved = video_store.load_video_analysis(session_id, kind) or {}
        rows = saved.get("rows") if saved.get("cycles") == video.get("cycles") else None
    return {**video, "crank": crank_angle_track(rows, video.get("cycles") or []) if rows else None}


def _video_emg(session_id: str, kind: str, channels: dict, video: dict, manual: float | None,
               *, saved_alignment: dict | None = None) -> dict:
    """Align the video cycles to EMG (automatically unless ``manual``) and analyse EMG per cycle.

    Returns ``emg_alignment`` plus either ``emg_cycles`` (also saved for the
    combined-analysis page) or ``emg_error``.
    """
    from .cycle_emg import analyze_video_cycle_emg, estimate_emg_anchor
    video = _with_crank(session_id, kind, video)
    # Kept with every report so the alignment can be redone without pose tracking.
    # A report without emg_sha256 is never shown on the combined-analysis page.
    cycle_keys = ("cycles", "source_start_s", "source_end_s", "side", "crank", "first_cycle_number")
    cycles_only = {key: video.get(key) for key in cycle_keys}

    def keep_cycles(alignment: dict) -> None:
        # A failed re-alignment of the same cycles never replaces the finished
        # analysis; new cycles (a new pose analysis) always replace it.
        saved = video_store.load_slot_cycle_report(session_id, kind) or {}
        saved_video = saved.get("video") or {}
        same_cycles = all(saved_video.get(key) == cycles_only[key] for key in ("cycles", "side"))
        if not (same_cycles and (saved.get("profiles") or saved.get("stale"))):
            video_store.save_cycle_report(session_id, kind, {"video": cycles_only, "alignment": alignment})

    emg_file = _get_file(session_id, "emg")
    if emg_file is None:
        keep_cycles({})
        return {"emg_alignment": {"state": "needs emg", "anchor_s": None, "reason": "這筆測試沒有原始 EMG CSV。",
                                  "matched_cycles": 0, "method": "none", "confidence": "none", "alternatives": []}}
    out = {}
    with temporary_files() as temp_path:
        emg_path = temp_path("emg.csv")
        emg_path.write_bytes(emg_file[1])
        alignment = saved_alignment
        if alignment is None:
            pedal_file = _get_file(session_id, "pedal")
            pedal_path = None
            if pedal_file is not None:
                pedal_path = temp_path("pedal.csv")
                pedal_path.write_bytes(pedal_file[1])
            alignment = estimate_emg_anchor(emg_path, video, video_store.capture_metadata(session_id, kind), pedal_path)
        if manual is not None:
            alignment = {**alignment, "state": "aligned", "anchor_s": manual, "method": "manual",
                         "confidence": "user", "auto_anchor_s": alignment.get("anchor_s"),
                         "reason": "使用手動輸入的對齊秒數。"}
        out["emg_alignment"] = alignment
        if alignment["anchor_s"] is None:
            keep_cycles(alignment)
            return out
        try:
            metrics = analyze_video_cycle_emg(emg_path, video, alignment["anchor_s"],
                                              _emg_channel_sides(emg_path, channels))
        except (ValueError, OSError, KeyError) as exc:
            out["emg_error"] = str(exc)
            keep_cycles(alignment)
            return out
    report = {key: json.loads(metrics[key].to_json(orient="records")) for key in ("cycles", "profiles", "summary")}
    report.update(sync=metrics["sync"], settings=metrics["settings"], alignment=alignment,
                  emg_sha256=hashlib.sha256(emg_file[1]).hexdigest(), video=cycles_only)
    video_store.save_cycle_report(session_id, kind, report)
    out["emg_cycles"] = report
    return out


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
        result = analyze_video_angles(path, side, roi=roi)
        previous = video_store.load_video_analysis(session_id, kind) or {}
        stage("render")
        result["skeleton_error"] = _render_skeleton(session_id, kind, path, result)
        video_store.save_video_analysis(session_id, kind, result)
        if not result["skeleton_error"]:
            video_store.prune_skeletons(session_id, kind,
                                        keep={result["skeleton_revision"], previous.get("skeleton_revision")})
        stage("emg")
        try:
            result_emg = _video_emg(session_id, kind, _session_channels(session_id), result, manual)
            if result_emg.get("emg_error"):
                raise ValueError(result_emg["emg_error"])
        except (KeyError, ValueError, OSError) as exc:
            # The skeleton is already playable even if the optional EMG step fails.
            logger.warning("Video EMG failed for %s (%s): %s", session_id, kind, exc)

    return _enqueue(session_id, kind, ("pose", side, manual, *roi.values()), work)


def _restore_skeleton(session_id, kind, stage):
    """Regenerate a missing clip from existing pose rows without running recognition."""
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
    """Queue upgrades of saved angle reports without blocking a reader."""
    queued = False
    for kind in video_store.SLOTS:
        report = video_store.load_slot_cycle_report(session_id, kind) or {}
        alignment = report.get("alignment") or {}
        if not report.get("stale") or alignment.get("anchor_s") is None or not (report.get("video") or {}).get("cycles"):
            continue
        def work(stage, slot=kind):
            # Another analysis may have completed between the initial read and enqueue.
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
            _video_emg(session_id, slot, _session_channels(session_id), current["video"], manual,
                       saved_alignment=saved_alignment)

        try:
            video_jobs.enqueue(session_id, kind, ("upgrade-emg",), work)
            queued = True
        except (video_jobs.BusyError, video_jobs.QueueFullError):
            continue
    return queued


def _with_clip(session_id: str, kind: str, result: dict) -> dict:
    revision = result.get("skeleton_revision")
    if revision:
        if video_store.get_skeleton_path(session_id, kind, revision):
            result["skeleton_url"] = url_for("analysis.watch_skeleton", session_id=session_id,
                                             kind=kind, revision=revision)
        return result
    version = video_store.skeleton_version(session_id, kind)
    if version is not None and not result.get("skeleton_error"):
        skeleton_url = url_for("analysis.watch_skeleton", session_id=session_id, kind=kind)
        result["skeleton_url"] = f"{skeleton_url}?v={version}"
    return result


def _render_skeleton(session_id: str, kind: str, source_video, result: dict) -> str | None:
    """Burn the skeleton clip for a fresh analysis, store it and record it in the DB.

    Best-effort: a failure here is logged and flashed but never breaks the
    analysis itself (the pose/EMG result is already saved).
    """
    from .render_skeleton import render_skeleton_video
    revision = uuid4().hex
    target = video_store.skeleton_path(session_id, kind, revision)
    try:
        render_skeleton_video(source_video, result, target)
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        logger.warning("骨架影片產生失敗 %s (%s)：%s", session_id, kind, exc)
        return "無法產生骨架影片，請稍後重新分析。"
    _record_skeleton_file(session_id, kind, target)
    result["skeleton_revision"] = revision
    return None


def _record_skeleton_file(session_id: str, kind: str, skeleton_file) -> None:
    """Insert (or refresh) the ``source_file`` row for the stored skeleton clip.

    The bytes stay on disk under ``data/sessions/<id>/videos/``; the DB only
    keeps the pointer (filename, sha256, size, rel_path). Skipped quietly when
    the session is not in the database.
    """
    from modules.services import pg
    from modules.services.normalized_sessions import _session_pk
    try:
        with skeleton_file.open("rb") as stream:
            sha = hashlib.file_digest(stream, "sha256").hexdigest()
        size = skeleton_file.stat().st_size
        rel_path = f"{session_id}/videos/{skeleton_file.name}"
        with pg.transaction() as conn, conn.cursor() as cur:
            pk = _session_pk(cur, session_id)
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
    except Exception:  # noqa: BLE001 - DB is optional here; never break analysis
        logger.exception("寫入骨架影片的 source_file 紀錄失敗 %s (%s)", session_id, kind)


@analysis_bp.get("/sessions/<session_id>/video/<kind>/analysis")
def saved_video_analysis(session_id: str, kind: str):
    """The last saved analysis of this camera (cycles, pose, EMG alignment), or 404."""
    _require_slot(session_id, kind)
    result = video_store.load_video_analysis(session_id, kind)
    if result is None:
        return jsonify({"error": "這支影片尚未分析。"}), 404
    report = video_store.load_slot_cycle_report(session_id, kind) or {}
    report_video = report.get("video") or {}
    same_cycles = report_video.get("cycles") == result.get("cycles") and (
        report_video.get("side") or "R") == (result.get("side") or "R")
    # Attach the EMG report only if it was made from these very cycles and the
    # EMG file it used is still the session's current one.
    result["emg_alignment"] = (report.get("alignment") or {}) if same_cycles else {}
    emg_sha = report.get("emg_sha256")
    if same_cycles and emg_sha and emg_sha != source_sha256(session_id, "emg"):
        result["emg_alignment"] = {**result["emg_alignment"], "anchor_s": None,
                                   "reason": "EMG 檔案已更換，請重新分析影片。"}
    _with_clip(session_id, kind, result)
    result["can_restore_skeleton"] = bool(result.get("rows") and not result.get("skeleton_url")
                                         and not result.get("skeleton_error"))
    # The measured crank track is used by server-side EMG and rendering, not the player.
    result.pop("crank", None)
    return jsonify(result)


@analysis_bp.post("/sessions/<session_id>/video/<kind>/emg-align")
def video_emg_align(session_id: str, kind: str):
    """Redo EMG alignment and per-cycle analysis from the saved video cycles (no pose tracking)."""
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
        result = _video_emg(session_id, kind, _session_channels(session_id), video, manual)
        if result.get("emg_error"):
            raise ValueError(result["emg_error"])

    return _enqueue(session_id, kind, ("align", manual), work)


@analysis_bp.post("/sessions/<session_id>/video/<kind>/delete")
def delete_video(session_id: str, kind: str):
    """Remove one camera's stored video from a test."""
    _require_slot(session_id, kind)
    try:
        with video_jobs.edit(session_id):
            deleted = video_store.delete(session_id, kind)
    except video_jobs.BusyError as exc:
        flash(str(exc), "warning")
        return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))
    if deleted:
        flash(f"{video_store.SLOT_LABELS[kind]}影片已刪除。", "success")
    elif video_store.has_video(session_id, kind):
        flash("影片目前無法刪除（可能正在播放），請稍後再試。", "danger")
    else:
        flash("找不到可刪除的影片。", "warning")
    return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))
