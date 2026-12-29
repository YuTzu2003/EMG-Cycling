"""分析頁的路由：測試明細、CSV 匯入、報告輸出、資料下載與跨測試比較。"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import re
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

import numpy as np
from flask import abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from markupsafe import Markup
from werkzeug.utils import secure_filename

from modules.blueprints.analysis import analysis_bp
from modules.blueprints.analysis.emg.baseline import load_raw_emg_csv
from modules.blueprints.analysis.emg.features import MV_PER_VOLT, emg_fatigue, extract_features, fatigue_trends
from modules.blueprints.analysis.emg.importers import (
    build_recording, emg_channel_sides, emg_columns, selected_uploads)
from modules.blueprints.analysis.emg.sensor_mapping import MAPPING_FILE, chineseChannelName, loadMappings
from modules.blueprints.analysis.emg.session_analysis import (
    analyze, deviation_level, deviation_limits, peak_envelope)
from modules.blueprints.analysis.emg.session_compare import compare_sessions, comparison_charts
from modules.blueprints.analysis.muscle_report import engine as muscle_report
from modules.blueprints.analysis.muscle_report.routes import VIEWS as MUSCLE_REPORT_VIEWS
from modules.blueprints.analysis.pdf_report import build_session_pdf
from modules.blueprints.analysis.pedal.analysis import analyze_pedal_records, summarize_pedal_records
from modules.blueprints.analysis.video import playback
from modules.blueprints.analysis.video.stability_compare import compare_stability
from modules.common import EMG_TIME_SCALE_SQL, duration_label, emg_time_scale, finite, format_local_time
from modules.services import analysis_cache, normalized_sessions, patients, pg, video_jobs, video_store
from modules.services.browser_pdf import render_pdf

REPORT_SECTIONS = {
    "pedal": "踏板分析", "emg": "肌電分析", "emg_fatigue": "肌電：特徵與疲勞",
    "angle_muscle": "角度：肌肉曲線", "angle_phase": "角度：指定角度", "angle_heatmap": "角度：全肌肉熱圖",
    "angle_polar": "角度：圓形角度圖", "muscle_scores": "整體分數",
}
ANGLE_SECTIONS = {
    "video": "影片分析", "muscle": "肌肉曲線", "phase": "前後段肌肉活化程度", "heatmap": "肌群踩踏角度熱圖",
    "polar": "圓形角度圖", "cycle": "每圈肌肉變化", "report": "整體分數",
}
# 舊網址的頁籤名稱仍可使用，對應到現在的頁籤。
ANGLE_SECTION_ALIASES = {"continuous": "video", "playback": "video", "profiles": "muscle", "overview": "muscle"}
EMG_FILE_MISSING = "找不到原始 EMG CSV，無法計算肌電特徵。"


@analysis_bp.context_processor
def report_options():
    return {"report_sections": REPORT_SECTIONS.items()}


# ── 測試資料快取 ──────────────────────────────────────────────

@lru_cache(maxsize=48)
def _get_session(session_id: str):
    return normalized_sessions.load_session(session_id)


@lru_cache(maxsize=48)
def _get_analysis(session_id: str):
    document = _get_session(session_id)[1]
    return analysis_cache.chart_data(session_id, "session-summary",
                                    _cache_signature("session-summary-v1", document), lambda: analyze(document))


@lru_cache(maxsize=48)
def _get_files(session_id: str):
    return tuple(normalized_sessions.list_files(session_id))


def clear_session_caches() -> None:
    for cached in (_get_session, _get_analysis, _get_files):
        cached.cache_clear()


def _require_session(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    return found


def _download(payload: bytes, mimetype: str, filename: str):
    return send_file(io.BytesIO(payload), mimetype=mimetype, as_attachment=True, download_name=filename)


def _pdf_download(payload: bytes, record: dict):
    response = _download(payload, "application/pdf",
                         secure_filename(f"rehab-analysis-{record['patient_id']}-{record['session_id']}.pdf"))
    response.headers["Cache-Control"] = "no-store"
    return response


# ── 匯入、修改與刪除 ──────────────────────────────────────────

@analysis_bp.route("/upload", methods=["GET", "POST"])
def upload():
    if request.method == "GET":
        return redirect(url_for("patients.sessions", upload=1, test_id=request.args.get("test_id", "").strip()))
    target_id = request.form.get("test_id", "").strip()
    test_item = request.form.get("test_item", "").strip()

    def retry(message: str):
        flash(message, "danger")
        return redirect(url_for("patients.sessions", upload=1, test_id=target_id))

    if len(test_item) > 100:
        return retry("測試項目最多 100 字。")
    target = _get_session(target_id) if target_id else None
    if target_id and target is None:
        return retry("找不到指定的測試紀錄。")
    patient = patients.get_patient(target[0]["patient_id"] if target else request.form.get("patient_id", ""))
    if patient is None:
        return retry("請先選擇已建立的病人。")
    uploads = selected_uploads(request.files)
    if not uploads or any(Path(file.filename).suffix.lower() != ".csv" for file in uploads.values()):
        return retry("請至少上傳一個 CSV 檔案。")
    try:
        recording, files = build_recording(uploads, patient)
        if target:
            identifier = normalized_sessions.replace(target_id, recording, files,
                                                     action_type=target[0].get("test_item"))
        else:
            identifier = normalized_sessions.save(recording, files, action_type=test_item)
    except (ValueError, OSError, TypeError, OverflowError) as exc:
        return retry(f"匯入失敗：{exc}")
    clear_session_caches()
    flash("CSV 已匯入並建立分析測試。", "success")
    return redirect(url_for("analysis.session_detail", session_id=identifier))


@analysis_bp.post("/sessions/<session_id>/edit")
def edit_session(session_id: str):
    test_item = request.form.get("test_item", "").strip()
    if not test_item or len(test_item) > 100:
        flash("測試項目不可空白，且最多 100 字。", "warning")
        return redirect(url_for("patients.sessions"))
    patient_id = normalized_sessions.rename(session_id, test_item)
    if patient_id is None:
        abort(404)
    clear_session_caches()
    flash("測試項目已更新。", "success")
    return redirect(url_for("patients.sessions", patient_id=patient_id))


@analysis_bp.post("/sessions/<session_id>/delete")
def delete_session(session_id: str):
    record, _document = _require_session(session_id)
    try:
        deleted = normalized_sessions.delete(session_id)
        clear_session_caches()
    except video_jobs.BusyError as exc:
        flash(str(exc), "warning")
        return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))
    except OSError:
        flash("測試資料已刪除，但部分來源檔案無法移除。", "warning")
    else:
        if deleted:
            flash("測試分析與來源資料已刪除。", "success")
        else:
            flash("找不到要刪除的測試紀錄，資料未變更。請重新整理後再試。", "warning")
    response = redirect(url_for("patients.sessions", patient_id=record["patient_id"]))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


# ── 測試明細頁的圖表與表格資料 ────────────────────────────────

def _emg_ride_charts(document: dict, result: dict) -> tuple[list[dict], list[dict]]:
    """每條肌肉的平均／最大 RMS 長條，以及每秒峰值的包絡線。"""
    mappings = loadMappings()
    rows_by_slot: dict[str, list[dict]] = {}
    for row in document["emg"]:
        rows_by_slot.setdefault(str(row["slot"]), []).append(row)
    bars, envelopes = [], []
    for slot in sorted(result["emg"], key=int):
        stats = result["emg"][slot]["rms_mv"]
        if stats["mean"] is None:
            continue
        label = chineseChannelName("", mappings, document["channels"].get(slot, {}))
        points = peak_envelope(rows_by_slot[slot])
        bars.append({"label": label, "mean": stats["mean"], "peak": stats["p95"]})
        envelopes.append({"slot": slot, "label": label,
                          "data": [list(point) for point in points[::max(1, len(points) // 2000)]]})
    return bars, envelopes


def _compute_waveforms(session_id: str, slots: list[str], target_bins: int = 1800) -> dict:
    """原始波形降採樣：每個區段只留最小與最大值，縮小資料量仍保留尖峰。"""
    with normalized_sessions.source_paths(session_id, "emg") as paths:
        try:
            times, columns, rate = load_raw_emg_csv(paths["emg"])
        except (KeyError, ValueError, OSError):
            return {}
    times = times * emg_time_scale(rate)
    headers = emg_columns(loadMappings(), columns)
    size = max(1, len(times) // target_bins)
    waveforms = {}
    for slot in slots:
        if int(slot) not in headers:
            continue
        signal = columns[headers[int(slot)]] * MV_PER_VOLT
        band = []
        for start in range(0, len(times), size):
            segment = signal[start:start + size]
            for index in sorted({start + int(np.argmin(segment)), start + int(np.argmax(segment))}):
                band.append([round(float(times[index]), 3), round(float(signal[index]), 4)])
        waveforms[slot] = {"raw": band, "duration_s": round(float(times[-1]), 3)}
    return waveforms


def _cache_signature(*parts) -> str:
    """快取鍵含原始檔雜湊與肌肉對應設定的修改時間，任一改變就重新計算。"""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()


def _add_waveforms(session_id: str, envelopes: list[dict]) -> None:
    """原始波形降取樣後才送到前端，結果存檔重複使用。"""
    slots = [item["slot"] for item in envelopes]
    signature = _cache_signature("emg-waveforms-v2", normalized_sessions.source_sha256(session_id, "emg"),
                                 MAPPING_FILE.stat().st_mtime_ns, slots)
    waveforms = analysis_cache.emg_waveforms(session_id, signature, lambda: _compute_waveforms(session_id, slots))
    for item in envelopes:
        item.update(waveforms.get(item["slot"], {}))


def _channel_labels(columns, channels: dict) -> dict:
    mappings = loadMappings()
    labels = {}
    for index, column in enumerate(columns, 1):
        slot = re.match(r"^S(\d+)(?:[_-]|$)", column, flags=re.IGNORECASE)
        record = channels.get(str(int(slot.group(1))), {}) if slot else {}
        labels[column] = chineseChannelName(column, mappings, record, fallback=f"未設定肌肉（通道 {index}）")
    return labels


def _compute_emg_features(session_id: str, channels: dict) -> dict:
    with normalized_sessions.source_paths(session_id, "emg") as paths:
        if "emg" not in paths:
            raise ValueError(EMG_FILE_MISSING)
        features = extract_features(paths["emg"])
        labels = _channel_labels(features["channels"], channels)
        report = render_template("feature_report.html", trends=fatigue_trends(features), labels=labels)
        try:
            fatigue = emg_fatigue(features, emg_channel_sides(paths["emg"], channels), labels)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            return {"report": report, "fatigue": None, "fatigue_error": str(exc)}
    return {"report": report, "fatigue": fatigue, "fatigue_error": None}


def _emg_features(session_id: str, channels: dict) -> dict:
    sha = normalized_sessions.source_sha256(session_id, "emg")
    if sha is None:
        raise ValueError(EMG_FILE_MISSING)
    signature = _cache_signature("emg-features-v2", sha, channels, MAPPING_FILE.stat().st_mtime_ns)
    return analysis_cache.emg_features(session_id, signature, lambda: _compute_emg_features(session_id, channels))


def _channel_overview(document: dict, result: dict) -> tuple[dict, dict]:
    """側欄的肌肉名稱，以及每個通道本次套用、隨測試儲存與過去測試的基準值。"""
    mappings = loadMappings()
    channels, baselines, priors = document["channels"], document["baselines"], document["prior_baselines"]
    applied: dict[str, float] = {}
    for point in document["emg"]:
        value = finite(point["base_rms_mv"])
        if value is not None:
            applied.setdefault(str(point["slot"]), value)
    names = {slot: chineseChannelName("", mappings, channel) for slot, channel in {**baselines, **channels}.items()}
    info = {}
    for slot in channels:
        delta = result["emg"].get(slot, {}).get("comparison", {}).get("mean")
        percent = 100 * delta / applied[slot] if delta is not None and applied.get(slot) else None
        info[slot] = {"applied": applied.get(slot), "percent": percent,
                      "level": deviation_level(percent, baselines.get(slot)),
                      "reference": baselines.get(slot, {}).get("rms_mv"),
                      "prior": priors.get(slot, {}).get("rms_mv")}
    return names, info


def _pedal_analysis(document: dict, ftp_w: int, session_id: str | None = None) -> tuple[dict | None, dict | None]:
    if session_id:
        cached = analysis_cache.chart_data(
            session_id, "pedal", _cache_signature("pedal-v1", document["pedal"], ftp_w),
            lambda: dict(zip(("summary", "performance"), _pedal_analysis(document, ftp_w))))
        return cached["summary"], cached["performance"]
    if not document["pedal"]:
        return None, None
    summary = summarize_pedal_records(document["pedal"])
    try:
        return summary, analyze_pedal_records(document["pedal"], ftp_w=ftp_w)
    except ValueError:
        return summary, None


def _pedal_charts(summary: dict | None, performance: dict | None) -> dict:
    rows = performance["series"] if performance else []

    def series(field: str, name: str) -> list[dict]:
        points = [[row["elapsed_s"], row[field]] for row in rows]
        return [{"name": name, "data": points}] if any(value is not None for _, value in points) else []

    left = [[row["elapsed_s"], row["left_balance_percent"]]
            for row in rows if row["left_balance_percent"] is not None]
    balance = [{"name": "左側", "data": left},
               {"name": "右側", "data": [[time_s, 100 - value] for time_s, value in left]}] if left else []
    averages = ("average_power_w", "maximum_power_w", "average_cadence_rpm", "maximum_cadence_rpm")
    return {"pedal_power_series": series("power_w", "功率"),
            "pedal_cadence_series": series("cadence_rpm", "踏頻"),
            "pedal_balance_series": balance,
            **{key: (summary or {}).get(key) for key in averages}}


def _cycle_report(session_id: str) -> tuple[dict | None, bool, bool]:
    """回傳影片週期報告、是否已有影片、是否正在更新；EMG 檔更換後舊報告視為失效。"""
    if not any(video_store.has_video(session_id, slot) for slot in video_store.SLOTS):
        return None, False, False
    updating = False
    report = video_store.load_cycle_report(session_id)
    if report and report.get("emg_sha256") != normalized_sessions.source_sha256(session_id, "emg"):
        report = None
    return report, True, updating


def _missing_report_reason(section: str, has_video: bool, updating: bool) -> str:
    """說明為什麼還不能顯示踩踏角度分析。"""
    if updating:
        return "正在更新左右腳的角度資料，稍後重新整理即可查看。"
    if section == "cycle":
        return ("需要先在影片頁完成踩踏週期偵測與 EMG 對齊，逐圈 EMG 會以影片偵測到的每一圈計算。" if has_video else
                "需要先上傳側面影片並在影片頁完成踩踏週期偵測，逐圈 EMG 以影片偵測到的每一圈計算。")
    return ("需要先在影片頁完成踩踏週期偵測與 EMG 對齊，才能顯示踩踏角度分析。" if has_video else
            "需要先上傳側面影片，並在影片頁完成踩踏週期偵測與 EMG 對齊，才能顯示週期分析。")


# ── 測試明細頁 ────────────────────────────────────────────────

@analysis_bp.get("/sessions/<session_id>")
def session_detail(session_id: str):
    """測試分析頁；只計算目前頁籤需要的內容，圖表資料以 JSON 交給前端。"""
    record, document = _require_session(session_id)

    def redirect_to_features(*dropped: str):
        kept = {key: value for key, value in request.args.items() if key not in {*dropped, "session_id"}}
        return redirect(url_for("analysis.session_detail", session_id=session_id,
                                **{**kept, "view": "emg", "emg_section": "features"}))

    # 舊網址的 view=video／angle／cycle／continuous 都併入「綜合分析」。
    view = request.args.get("view", "emg")
    section = "video" if view == "video" else request.args.get(
        "angle_section", view if view in {"cycle", "continuous"} else "video")
    section = ANGLE_SECTION_ALIASES.get(section, section)
    if view == "report":
        view, section = "combined", "report"
    if view == "combined" and section == "report" and request.args.get("report_section") in {"normal", "quality"}:
        if request.args["report_section"] == "normal":
            return redirect(url_for("analysis.session_detail", session_id=session_id, view="combined", angle_section="polar"))
        return redirect(url_for("analysis.session_detail", session_id=session_id, view="files", _anchor="muscle-quality"))
    if view in {"video", "angle", "cycle", "continuous"}:
        view = "combined"
    if view not in {"pedal", "emg", "combined", "report", "files"}:
        abort(404)
    baseline_test = normalized_sessions.is_baseline_test(record["test_item"], len(document["baselines"]))
    if baseline_test and (view not in {"emg", "files"} or "emg_section" in request.args):
        return redirect(url_for("analysis.session_detail", session_id=session_id, view="emg"))
    report_view = request.args.get("report_section", "scores")
    if report_view not in MUSCLE_REPORT_VIEWS:
        abort(404)
    emg_section = request.args.get("emg_section", "overview")
    if section == "fatigue" or view == "emg" and emg_section == "fatigue":
        return redirect_to_features("angle_section" if section == "fatigue" else "emg_section")
    if emg_section != "features":
        emg_section = "overview"
    if section == "cycle8":
        return redirect(url_for("analysis.session_detail", session_id=session_id, view="combined", angle_section="cycle"))
    if section not in ANGLE_SECTIONS:
        abort(404)
    ftp_w = request.args.get("ftp_w", 200, type=int)
    if not 1 <= ftp_w <= 600:
        ftp_w = 200
    angle_query = [(key, value) for key, value in _report_settings(request.args).items() if key != "angle_section"]

    result = _get_analysis(session_id)
    files = _get_files(session_id)
    has_emg_file = any(item["kind"] == "emg" for item in files)
    summary, performance = _pedal_analysis(document, ftp_w, session_id)
    ride_charts = analysis_cache.chart_data(
        session_id, "emg-overview", _cache_signature("emg-overview-v1", document["emg"],
            document["channels"], result["emg"], baseline_test, MAPPING_FILE.stat().st_mtime_ns),
        lambda: dict(zip(("bars", "envelopes"), ([], []) if baseline_test else _emg_ride_charts(document, result))))
    bars, envelopes = ride_charts["bars"], ride_charts["envelopes"]

    features, feature_error = {}, None
    if view == "emg" and emg_section == "overview" and has_emg_file and envelopes:
        _add_waveforms(session_id, envelopes)
    elif view == "emg" and emg_section == "features":
        try:
            if not has_emg_file:
                raise ValueError("這筆測試尚未保存原始 EMG CSV，無法計算肌電特徵。")
            features = _emg_features(session_id, document["channels"])
        except (ValueError, OSError, KeyError, TypeError) as exc:
            feature_error = str(exc)

    report = angle_error = None
    if view == "combined" and section not in {"video", "report"}:
        report, has_video, updating = _cycle_report(session_id)
        if not report:
            angle_error = _missing_report_reason(section, has_video, updating)
        else:
            # 不同圖表沿用已完成的週期結果；不會在開頁時啟動影片分析。
            source_report = report
            report = analysis_cache.chart_data(session_id, "cycle",
                _cache_signature("cycle-charts-v1", section, analysis_cache.video_signature(session_id)),
                lambda: source_report if section == "cycle" else {
                    **source_report, "cycles": [{key: value for key, value in row.items()
                        if key not in {"trace_deg", "trace_pct"}} for row in source_report.get("cycles") or []]})

    videos = video_store.present(session_id)
    muscle, muscle_labels = None, {}
    analyzed = video_store.latest_video_analysis(session_id) is not None
    if view == "files" or view == "combined" and section in {"report", "polar"}:
        muscle = muscle_report.load(session_id)
        if muscle:
            muscle_labels = _channel_labels([row["name"] for row in muscle["quality"]["channels"]], document["channels"])
    names, baseline_info = _channel_overview(document, result)
    yellow_limit, red_limit = deviation_limits(next(iter(document["baselines"].values()), None))
    baseline_only = not document["emg"] and document["baselines"]
    return render_template(
        "session_detail.html", record=record, files=files, analysis=result,
        selected_view=view, emg_section=emg_section, angle_sections=ANGLE_SECTIONS, angle_section=section,
        ftp_w=ftp_w, angle_query=angle_query,
        angle_query_suffix=f"&{urlencode(angle_query)}" if angle_query else "",
        chart_payload=analysis_cache.chart_data(session_id, "overview",
            _cache_signature("overview-v1", bars, envelopes, summary, performance),
            lambda: {"emg_bars": bars, "emg_envelopes": envelopes, **_pedal_charts(summary, performance)}),
        pedal_summary=summary, pedal_performance=performance,
        pedal_sample_count=len(document["pedal"]), trainer_sample_count=len(document["trainer"]),
        patient_gender=document["subject"]["gender"],
        test_duration_label=duration_label(record["duration_seconds"] if baseline_only else result["duration_s"], "—"),
        baseline_test=baseline_test, baseline_records=document["baselines"], emg_channel_names=names, emg_baseline_info=baseline_info,
        emg_baseline_limits={"yellow": yellow_limit, "red": red_limit},
        feature_report_html=Markup(features["report"]) if features else None, feature_error=feature_error,
        emg_fatigue=features.get("fatigue"), fatigue_error=features.get("fatigue_error"),
        video_cycle_report=report, angle_error=angle_error,
        muscle_report=muscle, muscle_labels=muscle_labels, video_analyzed=analyzed,
        muscle_report_views=MUSCLE_REPORT_VIEWS, report_view=report_view,
        session_videos=videos, video_slots=video_store.view_slots(session_id, videos))


@analysis_bp.get("/sessions/<session_id>/playback-data")
def playback_data(session_id: str):
    """影片分析頁同步播放的影片位置與訊號；所有時間都以 EMG 第一筆為 0 秒。"""
    record, document = _require_session(session_id)
    if normalized_sessions.is_baseline_test(record["test_item"], len(document["baselines"])):
        abort(404)
    sha = normalized_sessions.source_sha256(session_id, "emg")
    if sha is None:
        return jsonify(error="這筆測試沒有原始 EMG CSV，無法同步播放。"), 422
    signature = _cache_signature("emg-playback-v1", sha, normalized_sessions.source_sha256(session_id, "pedal"))
    try:
        with normalized_sessions.source_paths(session_id, "emg", "pedal") as paths:
            if "emg" not in paths:
                raise ValueError("找不到原始 EMG CSV，無法同步播放。")
            curves = analysis_cache.emg_playback(
                session_id, signature, lambda: playback.emg_curves(paths["emg"], paths.get("pedal")))
            sides = emg_channel_sides(paths["emg"], document["channels"])
    except (ValueError, OSError, KeyError) as exc:
        return jsonify(error=str(exc)), 422
    labels = _channel_labels(curves["channels"], document["channels"])
    videos = playback.videos(session_id, sha, curves["first_sample_s"])
    response = jsonify(
        duration_s=curves["duration_s"], step_s=curves["step_s"], videos=videos,
        channels=[{"name": name, "label": labels[name], "side": {"R": "right", "L": "left"}.get(sides.get(name)), **curve}
                  for name, curve in curves["channels"].items()],
        pedal=analysis_cache.chart_data(session_id, "pedal-playback",
            _cache_signature("pedal-playback-v1", document["pedal"], curves["first_sample_s"]),
            lambda: playback.pedal_curves(document["pedal"], curves["first_sample_s"])))
    response.headers["Cache-Control"] = "no-store"
    return response


# ── 報告輸出 ──────────────────────────────────────────────────

def _report_settings(values) -> dict:
    """頁籤與報告之間沿用的顯示設定：FTP 與角度圖選項。"""
    return {key: value for key, value in values.items() if key == "ftp_w" or key.startswith("angle_")}


@analysis_bp.get("/sessions/<session_id>/report/print")
def print_report(session_id: str):
    """列印頁逐一載入選取的分析頁，供瀏覽器列印與 PDF 匯出共用。"""
    record, _document = _require_session(session_id)
    requested = request.args.getlist("section") if "selection" in request.args else list(REPORT_SECTIONS)
    if not requested or set(requested) - set(REPORT_SECTIONS):
        abort(400, "請至少選擇一個有效的分析項目。")
    pages = []
    for key, label in REPORT_SECTIONS.items():
        if key not in requested:
            continue
        params = {**_report_settings(request.args), "view": key}
        if key.startswith("angle_"):
            params.update(view="angle", angle_section=key.removeprefix("angle_"))
        elif key == "emg_fatigue":
            params.update(view="emg", emg_section="features")
        elif key == "muscle_scores":
            params.update(view="combined", angle_section="report")
        pages.append({"key": key, "label": label,
                      "url": url_for("analysis.session_detail", session_id=session_id, **params)})
    return render_template("print_report.html", record=record, report_pages=pages), 200, {"Cache-Control": "no-store"}


@analysis_bp.post("/sessions/<session_id>/report/download")
def download_web_pdf(session_id: str):
    record, _document = _require_session(session_id)
    sections = request.form.getlist("section")
    if not sections or set(sections) - set(REPORT_SECTIONS):
        return {"error": "請至少選擇一個有效的分析項目。"}, 400
    report_path = url_for("analysis.print_report", session_id=session_id, selection=1, section=sections,
                          **_report_settings(request.form))
    try:
        pdf = render_pdf(current_app._get_current_object(), report_path,
                         session_cookie=request.cookies.get(current_app.config["SESSION_COOKIE_NAME"]))
    except RuntimeError as exc:
        current_app.logger.warning("Web PDF export failed: %s", exc)
        return {"error": str(exc)}, 503
    return _pdf_download(pdf, record)


@analysis_bp.get("/sessions/<session_id>/report.pdf")
def download_pdf_report(session_id: str):
    """伺服器直接繪製的 PDF；「匯出 PDF」連結在 JavaScript 未載入時仍可使用。"""
    record, document = _require_session(session_id)
    summary, performance = _pedal_analysis(document, ftp_w=200, session_id=session_id)
    report, has_video, _updating = _cycle_report(session_id)
    error = None if report else (
        "需要先在影片頁完成踩踏週期偵測與 EMG 對齊，才能在報告中加入影片週期分析。" if has_video else
        "需要先上傳側面影片，並在影片頁完成踩踏週期偵測與 EMG 對齊，才能在報告中加入週期分析。")
    try:
        pdf = build_session_pdf(record, document, _get_analysis(session_id), pedal_summary=summary,
                                pedal_performance=performance, files=_get_files(session_id),
                                angle_error=error, video_cycle_report=report)
    except RuntimeError as exc:
        abort(503, str(exc))
    return _pdf_download(pdf, record)


# ── 資料下載 ──────────────────────────────────────────────────

# 資料庫存的是收集端標示的 EMG 時間，下載時換成實際秒數，才能和踏板、訓練台對齊。
PROCESSED_DATA_QUERIES = {
    "emg": f"""SELECT s.capture_id AS "TestID", {normalized_sessions.DURATION_SQL} AS "TestDurationSec",
        round((extract(epoch FROM (f.bucket_start - s.started_at)) * {EMG_TIME_SCALE_SQL})::numeric, 3) AS "TimeOffsetSec",
        sc.muscle_label AS "MuscleName", f.rms_mv AS "AvgRMSmV",
        f.max_rms_mv AS "MaxRMSmV", f.base_rms_mv AS "BaseRMSmV", f.deviation_pct AS "DeviationPct",
        f.alert AS "AlertStatus", f.quality AS "QualityStatus",
        s.started_at + (f.bucket_start - s.started_at) * {EMG_TIME_SCALE_SQL} AS "RecordedAt",
        CASE WHEN b.base_rms_mv IS NULL THEN 'No' ELSE 'Yes' END AS "HasBaselineReference",
        b.base_rms_mv AS "ReferenceBaselineRMSmV", b.base_time_sec AS "BaselineMeasurementSec",
        b.action_type AS "BaselineActionType", b.yellow_dev_pct AS "YellowDeviationPct",
        b.red_dev_pct AS "RedDeviationPct", b.quality AS "BaselineQualityStatus"
        FROM emg_feature f JOIN session s ON s.session_id=f.session_id
        LEFT JOIN session_channel sc ON sc.session_id=f.session_id AND sc.channel_no=f.channel_no
        LEFT JOIN LATERAL (
            SELECT cb.* FROM session_baseline cb
            WHERE cb.session_id=f.session_id AND cb.channel_no=f.channel_no
            ORDER BY cb.created_at DESC, cb.baseline_id DESC LIMIT 1) b ON TRUE
        WHERE s.capture_id=%s ORDER BY f.channel_no, f.bucket_start""",
    "pedal": f"""SELECT s.capture_id AS "TestID", {normalized_sessions.DURATION_SQL} AS "TestDurationSec",
        round(extract(epoch FROM (p.ts - s.started_at))::numeric, 3) AS "TimeOffsetSec",
        p.total_power_w AS "TotalPowerW", p.left_power_w AS "LeftPowerW", p.right_power_w AS "RightPowerW",
        p.left_balance_pct AS "LeftBalancePct", p.right_balance_pct AS "RightBalancePct",
        p.cadence_rpm AS "CadenceRPM", p.quality AS "QualityStatus", p.ts AS "RecordedAt"
        FROM pedal_sample p JOIN session s ON s.session_id=p.session_id
        WHERE s.capture_id=%s ORDER BY p.ts""",
    "trainer": f"""SELECT s.capture_id AS "TestID", {normalized_sessions.DURATION_SQL} AS "TestDurationSec",
        round(extract(epoch FROM (t.ts - s.started_at))::numeric, 3) AS "TimeOffsetSec",
        t.distance_km AS "DistanceKm", t.speed_kmh AS "SpeedKmh", t.power_w AS "PowerW",
        t.cadence_rpm AS "CadenceRPM", t.resistance_level AS "ResistanceLevel",
        t.heart_rate_bpm AS "HeartRateBpm", t.quality AS "QualityStatus", t.ts AS "RecordedAt"
        FROM trainer_sample t JOIN session s ON s.session_id=t.session_id
        WHERE s.capture_id=%s ORDER BY t.ts""",
    "baseline": f"""SELECT s.capture_id AS "TestID", {normalized_sessions.DURATION_SQL} AS "TestDurationSec",
        'Baseline reference' AS "RecordType", sc.muscle_label AS "MuscleName",
        b.base_rms_mv AS "BaseRMSmV", b.base_time_sec AS "BaselineMeasurementSec",
        b.action_type AS "BaselineActionType", b.yellow_dev_pct AS "YellowDeviationPct",
        b.red_dev_pct AS "RedDeviationPct", b.quality AS "BaselineQualityStatus", b.created_at AS "CreatedAt"
        FROM session_baseline b JOIN session s ON s.session_id=b.session_id
        LEFT JOIN session_channel sc ON sc.session_id=b.session_id AND sc.channel_no=b.channel_no
        WHERE s.capture_id=%s ORDER BY b.channel_no, b.created_at""",
}


@analysis_bp.get("/sessions/<session_id>/source-data")
def source_data(session_id: str):
    record, document = _require_session(session_id)
    return render_template("source_data.html", record=record, files=_get_files(session_id),
                           emg_rows=len(document["emg"]), pedal_rows=len(document["pedal"]),
                           trainer_rows=len(document["trainer"]))


@analysis_bp.get("/sessions/<session_id>/files/<kind>")
def download_file(session_id: str, kind: str):
    found = normalized_sessions.get_file(session_id, kind)
    if found is None:
        abort(404)
    filename, payload = found
    return _download(payload, "text/csv", secure_filename(filename) or f"{kind}.csv")


@analysis_bp.get("/sessions/<session_id>/processed-data/<kind>.csv")
def download_processed_data(session_id: str, kind: str):
    if kind not in PROCESSED_DATA_QUERIES:
        abort(404)
    _require_session(session_id)
    output = io.StringIO(newline="")
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(PROCESSED_DATA_QUERIES[kind], (session_id,))
        writer = csv.writer(output)
        writer.writerow([column[0] for column in cur.description])
        writer.writerows(cur.fetchall())
    return _download(output.getvalue().encode("utf-8-sig"), "text/csv; charset=utf-8",
                     f"{kind}-processed-{secure_filename(session_id) or 'session'}.csv")


# ── 跨測試比較 ────────────────────────────────────────────────

def _window_comparison(first: dict, second: dict, early_s: int, late_s: int) -> list[dict]:
    """兩次測試各取開始與結束的時間窗，比較同一條肌肉的平均 RMS。"""
    mappings = loadMappings()

    def grouped(document: dict) -> dict[str, list[tuple[float, float | None]]]:
        values: dict[str, list[tuple[float, float | None]]] = {}
        for point in document["emg"]:
            slot = str(point["slot"])
            label = document["channels"].get(slot, {}).get("mapping_name") or f"S{slot}"
            values.setdefault(label, []).append((float(point["time_s"]), point["rms_mv"]))
        return values

    def average(points, start: float, end: float) -> float | None:
        values = [rms for time_s, rms in points if rms is not None and start <= time_s <= end]
        return sum(values) / len(values) if values else None

    recordings = {"a": grouped(first), "b": grouped(second)}
    rows = []
    for label in sorted(recordings["a"].keys() | recordings["b"].keys()):
        fallback = f"未設定肌肉（{label}）" if re.fullmatch(r"S\d+", label) else "未設定肌肉名稱"
        row = {"label": chineseChannelName("", mappings, {"mapping_name": label}, fallback)}
        for key, recording in recordings.items():
            points = recording.get(label, [])
            end = max((time_s for time_s, _rms in points), default=-1)
            row[f"{key}_early"] = average(points, 0, early_s - 1) if end + 1 >= early_s else None
            row[f"{key}_late"] = average(points, max(0, end - late_s + 1), end) if end + 1 >= late_s else None
        rows.append(row)
    return rows


@analysis_bp.route("/compare", methods=["GET", "POST"])
def compare():
    patient_id = request.values.get("patient_id", "")
    early_s = late_s = 30
    result = charts = stability = None
    window_rows: list[dict] = []
    if request.method == "POST":
        try:
            early_s, late_s = (int(request.form.get(key, 30)) for key in ("early_s", "late_s"))
            if not (1 <= early_s <= 600 and 1 <= late_s <= 600):
                raise ValueError
        except ValueError:
            abort(400, "時間窗必須介於 1 到 600 秒。")
        first, second = (_get_session(request.form.get(key, "")) for key in ("first", "second"))
        if not first or not second or not first[0]["patient_id"] == second[0]["patient_id"] == patient_id:
            flash("請選擇同一位病人的兩筆不同測試。", "danger")
        elif first[0]["session_id"] == second[0]["session_id"]:
            flash("請選擇兩筆不同測試。", "danger")
        else:
            def compute_comparison():
                compared = compare_sessions(first[1], second[1])
                return {"result": compared, "window_rows": _window_comparison(first[1], second[1], early_s, late_s),
                        "charts": comparison_charts(first[1], second[1], compared),
                        "stability": compare_stability(*(
                            (record["session_id"], normalized_sessions.is_baseline_test(record["test_item"], len(document["baselines"])))
                            for record, document in (first, second)))}
            compared = analysis_cache.chart_data(first[0]["session_id"], "comparison",
                _cache_signature("comparison-v1", first, second, early_s, late_s,
                    MAPPING_FILE.stat().st_mtime_ns,
                    *(analysis_cache.video_signature(item[0]["session_id"]) for item in (first, second))),
                compute_comparison)
            result, window_rows = compared["result"], compared["window_rows"]
            charts, stability = Markup(compared["charts"]), compared["stability"]
    medians = [{"label": row["label"], "first": row["first"]["median_mv"], "second": row["second"]["median_mv"]}
               for row in (result or {}).get("channels", [])]
    choices = normalized_sessions.list_sessions(patient_id) if patient_id else []
    for item in choices:
        item["preview"] = [
            ("測試時間", format_local_time(item["started_at"], "—", "%Y/%m/%d %H:%M")), ("狀態", item["status"]),
            ("收集時間", duration_label(item["duration_seconds"], "—")),
            ("資料來源", "Qt 直接收集" if item["source"] == "qt" else "測試上傳"),
            ("測試項目", item["test_item"] or "—"), ("肌肉通道", item["emg_count"])]
    return render_template(
        "compare.html", patients=patients.list_patients(), patient_id=patient_id, choices=choices, result=result,
        window_rows=window_rows, charts=charts, stability=stability, early_s=early_s, late_s=late_s,
        comparison_chart_rows=[row for row in medians if None not in (row["first"], row["second"])])
