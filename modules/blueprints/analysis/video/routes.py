"""Video endpoints of the analysis blueprint: playback, upload and cycle analysis.

Registered on ``analysis_bp`` (imported at the end of ``views.py``), so endpoint
names stay ``analysis.watch_video`` etc. and every ``url_for`` is unchanged.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math

from flask import abort, flash, jsonify, redirect, request, send_file, url_for
from werkzeug.exceptions import RequestEntityTooLarge

from modules.services import video_store
from modules.services.file_storage import temporary_files
from modules.blueprints.analysis.views import _emg_channel_sides, _get_file, _get_session, analysis_bp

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
    if kind not in video_store.SLOTS or _get_session(session_id) is None:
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
    return _stream_mp4(video_store.get_skeleton_path(session_id, kind))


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
    if _get_session(session_id) is None:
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
    value = request.args.get("anchor_s")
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


def _video_emg(session_id: str, kind: str, channels: dict, video: dict, manual: float | None) -> dict:
    """Align the video cycles to EMG (automatically unless ``manual``) and analyse EMG per cycle.

    Returns ``emg_alignment`` plus either ``emg_cycles`` (also saved for the
    combined-analysis page) or ``emg_error``.
    """
    from .cycle_emg import analyze_video_cycle_emg, estimate_emg_anchor
    video = _with_crank(session_id, kind, video)
    # Kept with every report so the alignment can be redone without pose tracking.
    # A report without emg_sha256 is never shown on the combined-analysis page.
    cycles_only = {key: video.get(key) for key in ("cycles", "source_start_s", "source_end_s", "side", "crank")}

    def keep_cycles(alignment: dict) -> None:
        # A failed re-alignment of the same cycles never replaces the finished
        # analysis; new cycles (a new pose analysis) always replace it.
        saved = video_store.load_slot_cycle_report(session_id, kind) or {}
        if not saved.get("profiles") or (saved.get("video") or {}).get("cycles") != cycles_only["cycles"]:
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


@analysis_bp.get("/sessions/<session_id>/video/<kind>/joint-angles")
def video_joint_angles(session_id: str, kind: str):
    """Pose-track the video, find BDC cycles, align them to EMG and analyse EMG per cycle."""
    found = _get_session(session_id)
    if found is None or kind not in video_store.SLOTS:
        abort(404)
    path = video_store.get_web_path(session_id, kind)
    if path is None:
        abort(404)
    from .joint_angles import analyze_video_angles
    try:
        manual = _manual_anchor()
        roi = {key: float(request.args[f"roi_{key}"]) for key in ("x", "y", "w", "h")}
        result = analyze_video_angles(path, request.args.get("side", "R"), roi=roi)
        result["roi"] = roi
        video_store.save_video_analysis(session_id, kind, result)
        result["skeleton_error"] = _render_skeleton(session_id, kind, path, result)
        result.update(_video_emg(session_id, kind, found[1].get("channels", {}), result, manual))
        return jsonify(_with_clip(session_id, kind, result))
    except (KeyError, ValueError, OSError, ImportError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 422


def refresh_stale_reports(session_id: str) -> None:
    """Recompute, in crank degrees, any camera's EMG report made with the old cycle percent.

    Called by the combined page and the PDF so old analyses never disappear
    there; uses the saved cycles, pose frames and anchor (about a second).
    """
    found = _get_session(session_id)
    if found is None:
        return
    for kind in video_store.SLOTS:
        report = video_store.load_slot_cycle_report(session_id, kind) or {}
        alignment = report.get("alignment") or {}
        if not report.get("stale") or alignment.get("anchor_s") is None or not (report.get("video") or {}).get("cycles"):
            continue
        manual = alignment["anchor_s"] if alignment.get("method") == "manual" else None
        try:
            _video_emg(session_id, kind, found[1].get("channels", {}), report["video"], manual)
        except (KeyError, ValueError, OSError):
            continue


def _with_clip(session_id: str, kind: str, result: dict) -> dict:
    # The rendered skeleton is the player result. Keep the plain clip URL only
    # for older callers when rendering is unavailable.
    result["clip_url"] = None
    if video_store.has_skeleton(session_id, kind):
        # The skeleton file keeps a fixed name, so a re-analysis reuses the same
        # URL; a version token (the file mtime) busts the browser cache.
        version = video_store.skeleton_version(session_id, kind)
        skeleton_url = url_for("analysis.watch_skeleton", session_id=session_id, kind=kind)
        result["skeleton_url"] = f"{skeleton_url}?v={version}" if version else skeleton_url
    else:
        try:
            clip_id = video_store.make_analysis_clip(session_id, kind, result["source_start_s"], result["source_end_s"])
            result["clip_url"] = url_for("analysis.watch_analysis_clip", session_id=session_id, kind=kind, clip_id=clip_id)
        except (KeyError, ValueError, OSError, ImportError, RuntimeError) as exc:
            result.setdefault("skeleton_error", str(exc))
    return result


def _render_skeleton(session_id: str, kind: str, source_video, result: dict) -> str | None:
    """Burn the skeleton clip for a fresh analysis, store it and record it in the DB.

    Best-effort: a failure here is logged and flashed but never breaks the
    analysis itself (the pose/EMG result is already saved).
    """
    from .render_skeleton import render_skeleton_video
    target = video_store.skeleton_path(session_id, kind)
    try:
        render_skeleton_video(source_video, result, target)
    except (ValueError, OSError, ImportError, RuntimeError) as exc:
        video_store.clear_skeleton(session_id, kind)
        logger.warning("骨架影片產生失敗 %s (%s)：%s", session_id, kind, exc)
        flash("骨架影片產生失敗，已保留分析結果。", "warning")
        return str(exc)
    _record_skeleton_file(session_id, kind, target)
    return None


def _record_skeleton_file(session_id: str, kind: str, skeleton_file) -> None:
    """Insert (or refresh) the ``source_file`` row for the stored skeleton clip.

    The bytes stay on disk under ``data/sessions/<id>/videos/``; the DB only
    keeps the pointer (filename, sha256, size, rel_path). Skipped quietly when
    the session is not in the database.
    """
    from modules.services import pg
    from modules.services.normalized_sessions import _session_pk, _sha256_bytes
    try:
        content = skeleton_file.read_bytes()
        sha, size = _sha256_bytes(content), len(content)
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
    if result.get("crank") is None:
        result = _with_crank(session_id, kind, result)
    if not video_store.has_skeleton(session_id, kind) and result.get("rows"):
        source_video = video_store.get_web_path(session_id, kind)
        if source_video is not None:
            result["skeleton_error"] = _render_skeleton(session_id, kind, source_video, result)
    report = video_store.load_slot_cycle_report(session_id, kind) or {}
    same_cycles = (report.get("video") or {}).get("cycles") == result.get("cycles")
    if report.get("stale") and same_cycles and (report.get("alignment") or {}).get("anchor_s") is not None:
        # Made with the old time-based cycle percent: redo it in crank degrees,
        # keeping a manual anchor if the user had set one.
        alignment = report["alignment"]
        manual = alignment["anchor_s"] if alignment.get("method") == "manual" else None
        found = _get_session(session_id)
        if found is not None:
            _video_emg(session_id, kind, found[1].get("channels", {}), result, manual)
            report = video_store.load_slot_cycle_report(session_id, kind) or {}
    # Attach the EMG report only if it was made from these very cycles and the
    # EMG file it used is still the session's current one.
    emg_file = _get_file(session_id, "emg")
    current_emg = emg_file is not None and report.get("emg_sha256") == hashlib.sha256(emg_file[1]).hexdigest()
    result["emg_alignment"] = (report.get("alignment") or {}) if same_cycles else {}
    if report.get("profiles") and same_cycles and current_emg:
        result["emg_cycles"] = report
    elif same_cycles and report.get("profiles"):
        result["emg_alignment"] = {**result["emg_alignment"], "anchor_s": None,
                                   "reason": "EMG 檔案已更換，請重新分析影片。"}
    try:
        return jsonify(_with_clip(session_id, kind, result))
    except (KeyError, ValueError, OSError, ImportError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 422


@analysis_bp.get("/sessions/<session_id>/video/<kind>/emg-align")
def video_emg_align(session_id: str, kind: str):
    """Redo EMG alignment and per-cycle analysis from the saved video cycles (no pose tracking)."""
    found = _get_session(session_id)
    if found is None or kind not in video_store.SLOTS:
        abort(404)
    saved = video_store.load_slot_cycle_report(session_id, kind) or {}
    video = saved.get("video")
    if not video or not video.get("cycles"):
        return jsonify({"error": "請先分析這支影片的踩踏週期。"}), 409
    try:
        return jsonify(_video_emg(session_id, kind, found[1].get("channels", {}), video, _manual_anchor()))
    except (KeyError, ValueError, OSError) as exc:
        return jsonify({"error": str(exc)}), 422


@analysis_bp.post("/sessions/<session_id>/video/<kind>/delete")
def delete_video(session_id: str, kind: str):
    """Remove one camera's stored video from a test."""
    _require_slot(session_id, kind)
    if video_store.delete(session_id, kind):
        flash(f"{video_store.SLOT_LABELS[kind]}影片已刪除。", "success")
    elif video_store.has_video(session_id, kind):
        flash("影片目前無法刪除（可能正在播放），請稍後再試。", "danger")
    else:
        flash("找不到可刪除的影片。", "warning")
    return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))
