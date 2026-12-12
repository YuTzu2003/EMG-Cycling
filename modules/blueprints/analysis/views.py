from __future__ import annotations
import csv
import hashlib
import io
import json
import math
import re
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlencode
from uuid import uuid4
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for
from markupsafe import Markup
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.utils import secure_filename
from modules.services.pg import connect as _connection
from modules.services.file_storage import temporary_files
from modules.services import analysis_cache, video_jobs, video_store
from modules.services.normalized_sessions import (
    delete as _normalized_delete,
    get_file as _normalized_get_file,
    list_files as _normalized_list_files,
    list_sessions as _normalized_list_sessions,
    load_session as _normalized_load_session,
    replace as _normalized_replace,
    source_sha256,
    save as _normalized_save,
)
from modules.blueprints.analysis.emg.sensor_mapping import chineseChannelName, loadMappings, matchesCsvColumn, recordingChannelSides
from modules.blueprints.analysis.emg.importers import attach_pedal_csv, import_emg_csv
from modules.blueprints.analysis.pedal.analysis import (
    analyze_pedal_records, pedal_summary_lines, summarize_pedal_records,
)
from modules.blueprints.analysis.emg.session_analysis import add_point, analyze, new_session, peak_envelope, summary_lines
from modules.blueprints.analysis.emg.session_compare import compare_sessions, comparison_charts
from modules.blueprints.analysis.emg.visuals import feature_report, cycle_report, continuous_report, continuous_payload
from modules.blueprints.analysis.emg.fatigue import emg_fatigue
from modules.blueprints.analysis.emg.features import (
    FeatureSettings, extract_features, fatigue_trends)
from modules.blueprints.analysis.pedal.continuous_emg import ContinuousSettings, analyze_continuous_emg
from modules.blueprints.analysis.pdf_report import build_session_pdf
from modules.services.browser_pdf import render_pdf as _render_browser_pdf

ROOT = Path(__file__).resolve().parents[3]
analysis_bp = Blueprint("analysis", __name__, template_folder="templates")

REPORT_SECTIONS = (
    ("pedal", "踏板分析"), ("emg", "肌電分析"),
    ("emg_fatigue", "肌電：特徵與疲勞"),
    ("angle_muscle", "角度：肌肉曲線"),
    ("angle_phase", "角度：指定角度"), ("angle_heatmap", "角度：全肌肉熱圖"),
    ("angle_profiles", "角度：左右肌肉曲線"), ("angle_polar", "角度：圓形角度圖"),
    ("angle_cycle8", "角度：逐圈 8 角度"),
)



def _page_cycle_report(report, section):
    """The per-cycle 20-ms traces are only drawn on 逐圈 EMG; keep other pages light."""
    if not report or section == "cycle":
        return report
    return {**report, "cycles": [{k: v for k, v in row.items() if k not in {"trace_deg", "trace_pct"}}
                                 for row in report.get("cycles") or []]}

@analysis_bp.context_processor
def report_options():
    return {"report_sections": REPORT_SECTIONS}


@analysis_bp.get("/sessions/<session_id>/report/print")
def print_report(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    requested = request.args.getlist("section") if "selection" in request.args else [key for key, _ in REPORT_SECTIONS]
    if not requested or set(requested) - {key for key, _ in REPORT_SECTIONS}:
        abort(400, "請至少選擇一個有效的分析項目。")
    settings = {key: value for key, value in request.args.items()
                if key == "ftp_w" or key == "angle_settings" or key.startswith("angle_")}
    pages = []
    for key, label in REPORT_SECTIONS:
        if key not in requested:
            continue
        params = {**settings, "view": "angle" if key.startswith("angle_") else key}
        if key.startswith("angle_"):
            params["angle_section"] = key.removeprefix("angle_")
        if key == "emg_fatigue":
            params.update(view="emg", emg_section="features")
        pages.append({"key": key, "label": label,
                      "url": url_for("analysis.session_detail", session_id=session_id, **params)})
    response = render_template("print_report.html", record=found[0], report_pages=pages)
    return response, 200, {"Cache-Control": "no-store"}


@analysis_bp.post("/sessions/<session_id>/report/download")
def download_web_pdf(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    sections = request.form.getlist("section")
    if not sections or set(sections) - {key for key, _ in REPORT_SECTIONS}:
        return {"error": "請至少選擇一個有效的分析項目。"}, 400
    settings = {key: value for key, value in request.form.items()
                if key == "ftp_w" or key.startswith("angle_")}
    report_path = url_for("analysis.print_report", session_id=session_id, selection=1, section=sections, **settings)
    try:
        pdf = _render_browser_pdf(current_app._get_current_object(), report_path,
                                  session_cookie=request.cookies.get(current_app.config["SESSION_COOKIE_NAME"]))
    except RuntimeError as exc:
        current_app.logger.warning("Web PDF export failed: %s", exc)
        return {"error": str(exc)}, 503
    filename = secure_filename(f"rehab-analysis-{found[0]['patient_id']}-{session_id}.pdf") or "analysis.pdf"
    response = send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True, download_name=filename)
    response.headers["Cache-Control"] = "no-store"
    return response

def _rows(cursor, values):
    return [dict(zip([column[0] for column in cursor.description], row)) for row in values]

def _db_number(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _duration_label(value) -> str:
    seconds = _db_number(value)
    if seconds is None:
        return "—"
    total = max(0, round(seconds))
    hours, remainder = divmod(total, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours} 小時 {minutes:02d} 分 {seconds:02d} 秒"
    if minutes:
        return f"{minutes} 分 {seconds:02d} 秒"
    return f"{seconds} 秒"


@lru_cache(maxsize=48)
def _cached_session(session_id: str):
    """Keep the rebuilt database document available while a user changes tabs."""
    return _normalized_load_session(session_id)


@lru_cache(maxsize=48)
def _cached_analysis(session_id: str):
    found = _cached_session(session_id)
    return analyze(found[1]) if found else None


@lru_cache(maxsize=48)
def _cached_files(session_id: str):
    return tuple(_normalized_list_files(session_id))


def _clear_session_cache(session_id: str) -> None:
    """Invalidate all view data after an upload, replacement, or deletion."""
    _cached_session.cache_clear()
    _cached_analysis.cache_clear()
    _cached_files.cache_clear()


def _list_patients():
    with _connection() as db:
        cursor = db.cursor(); cursor.execute("SELECT patient_id AS patient_id, name, sex AS gender, notes FROM patient ORDER BY name, patient_id")
        return _rows(cursor, cursor.fetchall())

def _get_patient(patient_id):
    with _connection() as db:
        cursor = db.cursor(); cursor.execute("SELECT patient_id AS patient_id, name, sex AS gender, notes FROM patient WHERE patient_id=%s", (patient_id,))
        row = cursor.fetchone(); return _rows(cursor, [row])[0] if row else None

def _list_sessions(patient_id=None):
    return _normalized_list_sessions(patient_id)

def _save_recording(session, files, *, source="upload", action_type=None):
    return _normalized_save(session, files, source=source, action_type=action_type)

def _get_session(session_id):
    return _cached_session(session_id)

def _list_files(session_id):
    return list(_cached_files(session_id))

def _get_file(session_id, kind):
    return _normalized_get_file(session_id, kind)


def _emg_chart_series(document: dict) -> list[dict]:
    """Prepare JSON-safe EMG RMS series for the browser chart."""
    grouped: dict[str, list[list[float]]] = {}
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    names: dict[str, str] = {}
    for point in document.get("emg", []):
        try:
            time_s, rms = float(point["time_s"]), float(point["rms_mv"])
        except (KeyError, TypeError, ValueError):
            continue
        slot = str(point.get("slot", ""))
        if slot not in names:
            channel = document.get("channels", {}).get(slot, {})
            names[slot] = chineseChannelName(
                "", mappings, channel, fallback=f"未設定肌肉（S{slot}）")
        name = names[slot]
        grouped.setdefault(str(name), []).append([time_s, rms])
    return [{"name": name, "data": values[::max(1, len(values) // 1200)]}
            for name, values in sorted(grouped.items())]


def _emg_ride_charts(document: dict, result: dict) -> tuple[list[dict], list[dict]]:
    """Match the Qt ride view: RMS mean/peak bars and one-second peak envelopes."""
    channels = document.get("channels", {})
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    bars: list[dict] = []
    envelopes: list[dict] = []
    for slot in sorted(result.get("emg", {}), key=lambda value: int(value) if str(value).isdigit() else str(value)):
        stats = result["emg"][slot].get("rms_mv", {})
        if stats.get("mean") is None:
            continue
        label = chineseChannelName("", mappings, channels.get(str(slot), {}))
        display = f"S{int(slot):02d} {label}" if str(slot).isdigit() else str(label)
        rows = [row for row in document.get("emg", []) if str(row.get("slot")) == str(slot)]
        # Use p95 as the "burst level" instead of max — matches the teacher's
        # DataLake plots.py `muscles` chart and shrugs off single-sample spikes
        # from electrode pops that would otherwise dominate the bar height.
        peak = stats.get("p95")
        if peak is None:
            peak = stats.get("max")
        bars.append({"label": display, "mean": stats.get("mean"), "peak": peak})
        points = peak_envelope(rows)
        stride = max(1, len(points) // 2000)
        envelopes.append({"slot": str(slot), "label": display,
                          "data": [[time_s, value] for time_s, value in points[::stride]]})
    return bars, envelopes


def _attach_waveform_overlay(session_id: str, document: dict, envelopes: list[dict],
                             target_bins: int = 1800) -> None:
    """Overlay the original EMG waveform behind each RMS envelope.

    The archived raw EMG CSV is converted to mV only; it is deliberately not
    filtered or otherwise transformed.  Each channel is decimated to min/max
    points so a whole recording remains responsive in the browser while still
    retaining the original waveform's peaks.  Leaves envelopes untouched when
    the raw CSV is unavailable or unreadable.
    """
    if not envelopes:
        return
    emg_file = _get_file(session_id, "emg")
    if emg_file is None:
        return
    import numpy as np
    from modules.blueprints.analysis.emg.baseline import load_raw_emg_csv
    from modules.blueprints.analysis.emg.features import MV_PER_VOLT
    try:
        with temporary_files() as temp_path:
            emg_path = temp_path("emg.csv")
            emg_path.write_bytes(emg_file[1])
            times, columns, fs = load_raw_emg_csv(emg_path, limit_seconds=None)
    except (ValueError, OSError):
        return
    # slot -> raw CSV column, mirroring import_emg_csv's channel matching.
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    column_for_slot: dict[str, str] = {}
    for index, mapping in enumerate(mappings):
        header = next((name for name in columns if matchesCsvColumn(mapping, name)), None)
        if header is not None:
            column_for_slot[str(index + 1)] = header
    if not column_for_slot:
        return
    n = len(times)
    bin_size = max(1, n // max(1, target_bins))
    duration_s = round(float(times[-1]), 3)
    for item in envelopes:
        header = column_for_slot.get(str(item.get("slot")))
        if header is None:
            continue
        signal = columns[header] * MV_PER_VOLT
        band: list[list[float]] = []
        for start in range(0, n, bin_size):
            end = min(n, start + bin_size)
            segment = signal[start:end]
            lo = int(np.argmin(segment)) + start
            hi = int(np.argmax(segment)) + start
            first, second = (lo, hi) if lo <= hi else (hi, lo)
            band.append([round(float(times[first]), 3), round(float(signal[first]), 4)])
            if second != first:
                band.append([round(float(times[second]), 3), round(float(signal[second]), 4)])
        item["raw"] = band
        # The time range must be the actual recording duration, rather than
        # the last one-second RMS envelope sample.
        item["duration_s"] = duration_s


def _telemetry_chart_series(document: dict, stream: str, field: str, name: str) -> list[dict]:
    """Return a down-sampled ECharts time series from a recorded stream."""
    values: list[list[float]] = []
    for point in document.get(stream, []):
        try:
            values.append([float(point["time_s"]), float(point[field])])
        except (KeyError, TypeError, ValueError):
            continue
    stride = max(1, len(values) // 1200)
    return [{"name": name, "data": values[::stride]}] if values else []


def _pedal_chart_series(performance: dict | None) -> tuple[list[dict], list[dict], list[dict]]:
    """Format the same pedal time series used by the Qt summary workspace."""
    rows = (performance or {}).get("series", [])
    def series(field: str, name: str) -> list[dict]:
        # Keep missing samples as gaps, matching Qt's NaN line segments.
        points = [[row["elapsed_s"], row.get(field)] for row in rows]
        if not any(value is not None for _, value in points):
            return []
        return [{"name": name, "data": points}] if points else []
    balance_left = [[row["elapsed_s"], row["left_balance_percent"]]
                    for row in rows if row.get("left_balance_percent") is not None]
    balance = ([{"name": "左側", "data": balance_left},
                {"name": "右側", "data": [[time_s, 100 - value] for time_s, value in balance_left]}]
               if balance_left else [])
    return series("power_w", "功率"), series("cadence_rpm", "踏頻"), balance







def window_comparison(first: dict, second: dict, early_s: int, late_s: int) -> list[dict]:
    """Calculate each muscle's early and late RMS windows for two sessions."""
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    def grouped(document: dict) -> dict[str, list[dict]]:
        channels = document.get("channels", {})
        values: dict[str, list[dict]] = {}
        for point in document.get("emg", []):
            slot = str(point.get("slot", ""))
            label = channels.get(slot, {}).get("mapping_name") or f"S{slot}"
            values.setdefault(label, []).append(point)
        return values

    def average(points: list[dict], start: float, end: float) -> float | None:
        values = [float(row["rms_mv"]) for row in points if row.get("rms_mv") is not None
                  and start <= float(row["time_s"]) <= end]
        return sum(values) / len(values) if values else None

    a, b = grouped(first), grouped(second)
    rows = []
    for label in sorted(set(a) | set(b)):
        pair = []
        for points in (a.get(label, []), b.get(label, [])):
            end = max((float(row["time_s"]) for row in points), default=-1)
            pair.append((average(points, 0, early_s - 1) if end + 1 >= early_s else None,
                         average(points, max(0, end - late_s + 1), end) if end + 1 >= late_s else None))
        fallback = f"未設定肌肉（{label}）" if re.fullmatch(r"S\d+", label) else "未設定肌肉名稱"
        rows.append({"label": chineseChannelName("", mappings, {"mapping_name": label}, fallback),
                     "a_early": pair[0][0], "a_late": pair[0][1],
                     "b_early": pair[1][0], "b_late": pair[1][1]})
    return rows


def _analysis_sections(document: dict, result: dict, pedal_performance: dict | None, source_kinds: set[str]) -> list[dict]:
    """Describe every analysis available to the session-detail user interface."""
    has_angle_source = {"emg", "pedal"} <= source_kinds or {"emg", "angle"} <= source_kinds
    return [
        {"key": "emg", "title": "EMG 肌電分析", "description": "RMS、前後段變化、訊號品質與肌肉通道摘要。",
         "available": bool(result.get("emg")), "count": len(result.get("emg", {}))},
        {"key": "pedal", "title": "踏板動力分析", "description": "功率、迴轉速、左右平衡與踩踏圈數。",
         "available": bool(result.get("pedal")), "count": len(document.get("pedal", []))},
        {"key": "trainer", "title": "訓練器資料分析", "description": "阻力、速度、心率、距離與熱量。",
         "available": bool(result.get("trainer")), "count": len(document.get("trainer", []))},
        {"key": "load", "title": "負荷與同步關係", "description": "EMG 與負荷的 Pearson 相關、阻力區段與資料對齊。",
         "available": any(value is not None for value in result.get("load_relationship", {}).values()), "count": 0},
        {"key": "performance", "title": "踏板效能指標", "description": "功率分布、訓練區間與進階踏板表現。",
         "available": pedal_performance is not None, "count": 0},
        {"key": "angle", "title": "踩踏角度活化", "description": "依踩踏角度比較肌肉啟動區間、曲線與踩踏圈。",
         "available": has_angle_source, "count": 0},
        {"key": "compare", "title": "跨測試比較", "description": "選擇同一病人的兩次測試，檢視 RMS、雙側與時間窗變化。",
         "available": True, "count": 0},
    ]


def _pedal_performance_lines(performance: dict) -> list[str]:
    def value(key: str, unit: str, digits: int = 1) -> str:
        number = performance.get(key)
        return "--" if number is None else f"{float(number):.{digits}f} {unit}"

    return [
        f"累積踩踏輸出：{value('energy_kj', 'kJ')}",
        f"短時間最高平均：5 秒 {value('peak_5s_w', 'W')}｜60 秒 {value('peak_60s_w', 'W')}",
        f"資料完整度：{performance.get('observed_seconds', 0)}／{performance.get('observed_seconds', 0) + performance.get('missing_seconds', 0)} 秒（{value('coverage_percent', '%', 0)}）｜未收到 {performance.get('missing_seconds', 0)} 秒",
        f"零功率時間：{performance.get('coasting_seconds', 0)} 秒",
    ]








@analysis_bp.route("/upload", methods=["GET", "POST"])
def upload():
    if request.method == "GET":
        return redirect(url_for("patients.sessions", upload=1, test_id=request.args.get("test_id", "").strip()))
    target_test_id = request.form.get("test_id", "").strip()
    test_item = request.form.get("test_item", "").strip()
    retry_url = url_for("patients.sessions", upload=1, test_id=target_test_id)
    if request.method == "POST":
        if len(test_item) > 100:
            flash("測試項目最多 100 字。", "danger")
            return redirect(retry_url)
        target = _get_session(target_test_id) if target_test_id else None
        if target_test_id and target is None:
            flash("找不到指定的測試紀錄。", "danger")
            return redirect(retry_url)
        patient = _get_patient(target[0]["patient_id"]) if target else _get_patient(request.form.get("patient_id", ""))
        if patient is None:
            flash("請先選擇已建立的病人。", "danger")
            return redirect(retry_url)
        uploads = {kind: request.files.get(kind) for kind in ("emg", "pedal", "trainer", "angle")}
        uploads = {kind: file for kind, file in uploads.items() if file and file.filename}
        if not uploads or any(Path(file.filename).suffix.lower() != ".csv" for file in uploads.values()):
            flash("請至少上傳一個 CSV 檔案。", "danger")
            return redirect(retry_url)
        try:
            with temporary_files() as temp_path:
                paths = {}
                for kind, file in uploads.items():
                    filename = secure_filename(file.filename) or f"{kind}.csv"
                    path = temp_path(f"{kind}_{filename}")
                    file.save(path)
                    paths[kind] = path
                subject = {"patientId": patient["patient_id"], "name": patient["name"], "gender": patient["gender"]}
                recording = (import_emg_csv(paths["emg"], loadMappings(ROOT / "sensor_mapping.json"), subject)
                             if "emg" in paths else new_session(subject, {}))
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
                identifier = (_normalized_replace(target_test_id, recording, files,
                                                  action_type=target[0].get("test_item"))
                              if target else _save_recording(recording, files, source="upload",
                                                             action_type=test_item))
                _clear_session_cache(identifier)
            flash("CSV 已匯入並建立分析測試。", "success")
            return redirect(url_for("analysis.session_detail", session_id=identifier))
        except (ValueError, OSError, TypeError, OverflowError) as exc:
            flash(f"匯入失敗：{exc}", "danger")
    return redirect(retry_url)


def _channel_labels(columns, channels: dict | None = None) -> dict:
    """Map raw EMG CSV columns to the Chinese muscle names in sensor_mapping.json."""
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    saved = channels or {}
    labels = {}
    for index, column in enumerate(columns, 1):
        match = re.match(r"^S(\d+)(?:[_-]|$)", column, flags=re.IGNORECASE)
        record = saved.get(str(int(match.group(1))), {}) if match else {}
        labels[column] = chineseChannelName(
            column, mappings, record, fallback=f"未設定肌肉（通道 {index}）")
    return labels


def _emg_channel_sides(emg_path: Path, channels: dict) -> dict:
    """Left/right side of every EMG column, from the CSV header and the session's channel map."""
    with emg_path.open(encoding="utf-8-sig", newline="") as stream:
        headers = next(csv.reader(stream), [])
    sides, _ = recordingChannelSides(emg_path, headers, loadMappings(ROOT / "sensor_mapping.json"), channels)
    return sides


def _compute_emg_features(session_id: str, channels: dict) -> dict:
    emg_file = _get_file(session_id, "emg")
    if emg_file is None:
        raise ValueError("找不到原始 EMG CSV，無法計算肌電特徵。")
    with temporary_files() as temp_path:
        emg_path = temp_path("emg.csv")
        emg_path.write_bytes(emg_file[1])
        settings = FeatureSettings()
        features = extract_features(emg_path, settings)
        trends = fatigue_trends(features, settings)
        labels = _channel_labels(features["channels"], channels)
        report = str(feature_report(trends, labels))
        try:
            fatigue = emg_fatigue(emg_path, _emg_channel_sides(emg_path, channels), labels, features=features)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            return {"report": report, "fatigue": None, "fatigue_error": str(exc)}
    return {"report": report, "fatigue": fatigue, "fatigue_error": None}


def _run_pedal_emg(session_id: str, document: dict, source_kinds: set, label: str, analyze):
    """Run ``analyze(emg_path, pedal_path, sides)`` on the session's stored EMG + pedal CSVs."""
    if not ({"emg", "pedal"} <= source_kinds or {"emg", "angle"} <= source_kinds):
        raise ValueError(f"{label}分析需要原始 EMG CSV 與踏板 CSV（或校正角度 CSV）。")
    emg_file = _get_file(session_id, "emg")
    pedal_file = _get_file(session_id, "angle" if "angle" in source_kinds else "pedal")
    if emg_file is None or pedal_file is None:
        raise ValueError(f"原始 EMG 或踏板 CSV 不在伺服器上（紀錄存在但檔案遺失），無法做{label}分析。")
    with temporary_files() as temp_path:
        emg_path = temp_path("emg.csv")
        pedal_path = temp_path("pedal.csv")
        emg_path.write_bytes(emg_file[1])
        pedal_path.write_bytes(pedal_file[1])
        return analyze(emg_path, pedal_path, _emg_channel_sides(emg_path, document.get("channels", {})))


@analysis_bp.get("/sessions/<session_id>")
def session_detail(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    record, document = found
    selected_view = request.args.get("view", "emg")
    legacy_video = selected_view == "video"
    if legacy_video:
        selected_view = "combined"
    legacy_section = selected_view if selected_view in {"cycle", "continuous"} else None
    if selected_view in {"angle", "cycle", "continuous"}:
        selected_view = "combined"
    if selected_view not in {"pedal", "emg", "combined", "files", "video"}:
        abort(404)
    emg_section = request.args.get("emg_section", "overview")
    if emg_section not in {"overview", "features", "fatigue"}:
        emg_section = "overview"
    if selected_view == "emg" and emg_section == "fatigue":
        kept = {key: value for key, value in request.args.items() if key not in {"emg_section", "session_id"}}
        return redirect(url_for("analysis.session_detail", session_id=session_id, **kept, emg_section="features"))
    angle_sections = (
        ("video", "影片分析"),
        ("muscle", "肌肉曲線"),
        ("phase", "前後段肌肉活化程度"), ("heatmap", "肌群踩踏角度熱圖"),
        ("polar", "圓形角度圖"),
        ("cycle8", "逐圈 8 角度"),
        ("cycle", "逐圈 EMG"),
        ("continuous", "連續踏板＋EMG"),
    )
    angle_section = "video" if legacy_video else request.args.get("angle_section", legacy_section or "video")
    if angle_section == "profiles":
        angle_section = "muscle"
    if angle_section == "overview":  # 分析重點 was removed; old links land on the first tab
        angle_section = "muscle"
    if angle_section == "fatigue":  # moved to 肌電分析 (EMG only)
        kept = {key: value for key, value in request.args.items() if key not in {"view", "angle_section", "emg_section"}}
        return redirect(url_for("analysis.session_detail", session_id=session_id, **kept, view="emg", emg_section="features"))
    if angle_section not in {key for key, _ in angle_sections}:
        abort(404)
    # Keep a submitted Qt-equivalent configuration while users move between
    # report tabs (and even temporarily inspect pedal/EMG/file views).
    angle_query = [(key, value) for key, value in request.args.items()
                   if key != "angle_section" and (key in {"angle_settings", "ftp_w"} or key.startswith("angle_"))]
    angle_query_suffix = f"&{urlencode(angle_query)}" if angle_query else ""
    try:
        ftp_w = int(request.args.get("ftp_w", 200))
    except (TypeError, ValueError):
        ftp_w = 200
    if not 1 <= ftp_w <= 600:
        ftp_w = 200
    result = _cached_analysis(session_id)
    pedal_performance = None
    pedal_summary = None
    performance_lines: list[str] = []
    pedal_detail_lines: list[str] = []
    if document.get("pedal"):
        try:
            pedal_performance = analyze_pedal_records(document["pedal"], ftp_w=ftp_w)
            pedal_summary = summarize_pedal_records(document["pedal"])
            performance_lines = _pedal_performance_lines(pedal_performance)
            pedal_detail_lines = [*pedal_summary_lines(pedal_summary), "", *performance_lines]
        except (ValueError, KeyError, TypeError):
            # Old captures may not retain every timestamp field required by this optional analysis.
            performance_lines = ["此筆踏板原始資料缺少進階效能分析所需欄位。"]
    files = _list_files(session_id)
    source_kinds = {item["kind"] for item in files}
    ready_video = any(video_store.has_video(session_id, slot) for slot in video_store.SLOTS)
    if ready_video and selected_view == "combined" and angle_section != "video":
        _video_routes.refresh_stale_reports(session_id)
    video_cycle_report = video_store.load_cycle_report(session_id) if ready_video and selected_view == "combined" and angle_section != "video" else None
    if video_cycle_report and video_cycle_report.get("emg_sha256") != source_sha256(session_id, "emg"):
        video_cycle_report = None
    emg_bars, emg_envelopes = _emg_ride_charts(document, result)
    if selected_view == "emg" and emg_section == "overview" and "emg" in source_kinds:
        _attach_waveform_overlay(session_id, document, emg_envelopes)
    pedal_power_series, pedal_cadence_series, pedal_balance_series = _pedal_chart_series(pedal_performance)
    angle_error = None
    feature_report_html = None
    feature_error = None
    emg_fatigue_data = None
    fatigue_error = None
    cycle_report_html = None
    cycle_error = None
    continuous_report_html = None
    continuous_error = None
    continuous_data = None
    if selected_view == "combined" and angle_section not in {"video", "cycle", "continuous"} and not video_cycle_report:
        angle_error = ("需要先在影片頁完成踩踏週期偵測與 EMG 對齊，才能顯示踩踏角度分析。"
                       "若之前已分析過，打開影片頁會自動更新為量測的踩踏角度。"
                       if ready_video
                       else "需要先上傳側面影片，並在影片頁完成踩踏週期偵測與 EMG 對齊，才能顯示週期分析。")
    if selected_view == "emg" and emg_section == "features":
        if "emg" not in source_kinds:
            feature_error = "這筆測試尚未保存原始 EMG CSV，無法計算肌電特徵。"
        else:
            try:
                channels = document.get("channels", {})
                emg_sha = source_sha256(session_id, "emg")
                if emg_sha is None:
                    raise ValueError("找不到原始 EMG CSV，無法計算肌電特徵。")
                config = (ROOT / "sensor_mapping.json").stat().st_mtime_ns
                # Bump the revision whenever the feature calculations or report format change.
                key = json.dumps(["emg-features-v1", emg_sha, channels, config], sort_keys=True)
                signature = hashlib.sha256(key.encode()).hexdigest()
                cached = analysis_cache.emg_features(
                    session_id, signature, lambda: _compute_emg_features(session_id, channels))
                feature_report_html = Markup(cached["report"])
                emg_fatigue_data = cached["fatigue"]
                fatigue_error = cached["fatigue_error"]
            except (ValueError, OSError, KeyError, TypeError) as exc:
                feature_error = str(exc)
    if selected_view == "combined" and angle_section == "cycle":
        # Same video cycles as the other combined tabs (lowest ankle point to the next).
        if video_cycle_report:
            cycle_report_html = cycle_report(video_cycle_report)
        else:
            cycle_error = ("需要先在影片頁完成踩踏週期偵測與 EMG 對齊，逐圈 EMG 會以影片偵測到的每一圈計算。"
                           if ready_video else "需要先上傳側面影片並在影片頁完成踩踏週期偵測，逐圈 EMG 以影片偵測到的每一圈計算。")
    if selected_view == "combined" and angle_section == "continuous":
        try:
            continuous_result = _run_pedal_emg(
                session_id, document, source_kinds, "連續",
                lambda emg, pedal, sides: analyze_continuous_emg(
                    emg, pedal, sides, ContinuousSettings(),
                    # The video's pedal cycles add the third stream to the DataLake check.
                    video_cycles=((video_cycle_report or {}).get("video") or {}).get("cycles")))
            continuous_labels = _channel_labels(
                (ch["channel"] for ch in continuous_result["channels"]), document.get("channels"))
            continuous_report_html = continuous_report(continuous_result, continuous_labels)
            continuous_data = continuous_payload(continuous_result, continuous_labels)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            continuous_error = str(exc)
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    emg_channel_names = {}
    emg_baseline_info = {}
    for slot, channel in document.get("channels", {}).items():
        emg_channel_names[str(slot)] = chineseChannelName("", mappings, channel)
        values = [_db_number(point.get("base_rms_mv")) for point in document.get("emg", [])
                  if str(point.get("slot")) == str(slot)]
        applied = next((value for value in values if value is not None), None)
        reference = _db_number((document.get("baselines", {}).get(str(slot)) or {}).get("rms_mv"))
        prior = document.get("prior_baselines", {}).get(str(slot)) or {}
        emg_baseline_info[str(slot)] = {"applied": applied, "reference": reference,
                                        "prior": _db_number(prior.get("rms_mv")),
                                        "prior_date": str(prior.get("recorded_at") or "")[:10]}
    for slot, baseline in document.get("baselines", {}).items():
        emg_channel_names.setdefault(str(slot), chineseChannelName("", mappings, baseline))
    chart_payload = {
        "emg_bars": emg_bars,
        "emg_envelopes": emg_envelopes,
        "pedal_power_series": pedal_power_series,
        "pedal_cadence_series": pedal_cadence_series,
        "pedal_balance_series": pedal_balance_series,
        "average_power_w": pedal_summary.get("average_power_w") if pedal_summary else None,
        "maximum_power_w": pedal_summary.get("maximum_power_w") if pedal_summary else None,
        "average_cadence_rpm": pedal_summary.get("average_cadence_rpm") if pedal_summary else None,
        "maximum_cadence_rpm": pedal_summary.get("maximum_cadence_rpm") if pedal_summary else None,
    }
    session_videos = video_store.present(session_id)
    saved_video_kind = None
    if selected_view == "combined" and angle_section == "video":
        saved_video = [
            (kind, video_store.load_video_analysis(session_id, kind))
            for kind in video_store.SLOTS
            if session_videos.get(kind, {}).get("state") == "ready"
        ]
        saved_video = [(kind, item) for kind, item in saved_video if item]
        if saved_video:
            saved_video_kind = max(saved_video, key=lambda pair: pair[1].get("saved_at") or 0)[0]
    return render_template("session_detail.html", record=record, files=files, analysis=result,
                           selected_view=selected_view, angle_sections=angle_sections, angle_section=angle_section,
                           lines=summary_lines(result),
                           analysis_sections=_analysis_sections(document, result, pedal_performance, source_kinds),
                           pedal_performance=pedal_performance, performance_lines=performance_lines,
                           pedal_detail_lines=pedal_detail_lines, ftp_w=ftp_w, angle_query=angle_query,
                           emg_chart_series=_emg_chart_series(document),
                           pedal_summary=pedal_summary,
                           pedal_power_series=pedal_power_series,
                           pedal_cadence_series=pedal_cadence_series,
                           pedal_balance_series=pedal_balance_series,
                           trainer_power_series=_telemetry_chart_series(document, "trainer", "power_watts", "訓練器功率"),
                           emg_bars=emg_bars, emg_envelopes=emg_envelopes, chart_payload=chart_payload,
                           emg_sample_count=len(document.get("emg", [])),
                           pedal_sample_count=len(document.get("pedal", [])),
                           trainer_sample_count=len(document.get("trainer", [])),
                           patient_gender=(document.get("subject") or {}).get("gender"),
                           test_duration_label=_duration_label(record.get("duration_seconds") if not document.get("emg") and document.get("baselines") else (result or {}).get("duration_s")),
                           baseline_records=document.get("baselines", {}),
                           emg_channel_names=emg_channel_names, emg_baseline_info=emg_baseline_info,
                           angle_error=angle_error,
                           video_cycle_report=_page_cycle_report(video_cycle_report, angle_section),
                           angle_query_suffix=angle_query_suffix,
                           session_videos=session_videos, saved_video_kind=saved_video_kind,
                           feature_report_html=feature_report_html,
                           feature_error=feature_error, emg_section=emg_section,
                           emg_fatigue=emg_fatigue_data, fatigue_error=fatigue_error,
                           cycle_report_html=cycle_report_html, cycle_error=cycle_error,
                           continuous_report_html=continuous_report_html, continuous_error=continuous_error,
                           continuous_data=continuous_data)


@analysis_bp.post("/sessions/<session_id>/delete")
def delete_session(session_id: str):
    """Permanently delete one patient's stored test and source files."""
    found = _get_session(session_id)
    if found is None:
        abort(404)
    patient_id = found[0]["patient_id"]
    try:
        deleted = _normalized_delete(session_id)
        _clear_session_cache(session_id)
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
    response = redirect(url_for("patients.sessions", patient_id=patient_id))
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"
    return response


@analysis_bp.post("/sessions/<session_id>/edit")
def edit_session(session_id: str):
    """Update the visible test item without replacing measurement samples."""
    test_item = request.form.get("test_item", "").strip()
    if not test_item or len(test_item) > 100:
        flash("測試項目不可空白，且最多 100 字。", "warning")
        return redirect(url_for("patients.sessions"))
    with _connection() as db:
        with db.cursor() as cur:
            cur.execute("UPDATE session SET action_type = %s WHERE capture_id = %s RETURNING patient_id",
                        (test_item, session_id))
            row = cur.fetchone()
        if row is None:
            abort(404)
        db.commit()
    _clear_session_cache(session_id)
    flash("測試項目已更新。", "success")
    return redirect(url_for("patients.sessions", patient_id=row[0]))


@analysis_bp.get("/sessions/<session_id>/report.pdf")
def download_pdf_report(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    record, document = found
    result = _cached_analysis(session_id)
    files = _list_files(session_id)
    pedal_summary = pedal_performance = None
    if document.get("pedal"):
        try:
            pedal_summary = summarize_pedal_records(document["pedal"])
            pedal_performance = analyze_pedal_records(document["pedal"], ftp_w=200)
        except (ValueError, KeyError, TypeError):
            pass
    angle_error = None
    kinds = {item["kind"] for item in files}
    ready_video = any(video_store.has_video(session_id, slot) for slot in video_store.SLOTS)
    if ready_video:
        _video_routes.refresh_stale_reports(session_id)
    video_cycle_report = video_store.load_cycle_report(session_id) if ready_video else None
    if video_cycle_report and video_cycle_report.get("emg_sha256") != source_sha256(session_id, "emg"):
        video_cycle_report = None
    if not video_cycle_report:
        angle_error = ("需要先在影片頁完成踩踏週期偵測與 EMG 對齊，才能在報告中加入影片週期分析。"
                       if ready_video
                       else "需要先上傳側面影片，並在影片頁完成踩踏週期偵測與 EMG 對齊，才能在報告中加入週期分析。")
    try:
        pdf = build_session_pdf(record, document, result, pedal_summary=pedal_summary,
                                pedal_performance=pedal_performance, files=files,
                                angle_error=angle_error,
                                video_cycle_report=video_cycle_report)
    except RuntimeError as exc:
        abort(503, str(exc))
    filename = secure_filename(f"rehab-analysis-{record['patient_id']}-{session_id}.pdf") or "rehab-analysis.pdf"
    response = send_file(io.BytesIO(pdf), mimetype="application/pdf", as_attachment=True,
                         download_name=filename)
    response.headers["Cache-Control"] = "no-store"
    return response


@analysis_bp.get("/sessions/<session_id>/source-data")
def source_data(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    record, document = found
    result = _cached_analysis(session_id)
    return render_template("source_data.html", record=record, analysis=result,
                           files=_list_files(session_id),
                           emg_rows=len(document.get("emg", [])),
                           pedal_rows=len(document.get("pedal", [])),
                           trainer_rows=len(document.get("trainer", [])))


@analysis_bp.get("/sessions/<session_id>/files/<kind>")
def download_file(session_id: str, kind: str):
    found = _get_file(session_id, kind)
    if found is None:
        abort(404)
    return send_file(io.BytesIO(found[1]), mimetype="text/csv" if kind != "info" else "text/plain",
                     as_attachment=True, download_name=secure_filename(found[0]) or f"{kind}.csv")


@analysis_bp.get("/sessions/<session_id>/processed-data/<kind>.csv")
def download_processed_data(session_id: str, kind: str):
    """Export the exact per-test rows used by the website analysis."""
    queries = {
        "emg": """SELECT s.capture_id AS "TestID", s.test_time_sec AS "TestDurationSec",
            round(extract(epoch FROM (f.bucket_start - s.started_at))::numeric, 3) AS "TimeOffsetSec",
            sc.muscle_label AS "MuscleName", f.rms_mv AS "AvgRMSmV",
            f.max_rms_mv AS "MaxRMSmV", f.base_rms_mv AS "BaseRMSmV", f.deviation_pct AS "DeviationPct",
            f.alert AS "AlertStatus", f.quality AS "QualityStatus", f.bucket_start AS "RecordedAt",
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
        "pedal": """SELECT s.capture_id AS "TestID", s.test_time_sec AS "TestDurationSec",
            round(extract(epoch FROM (p.ts - s.started_at))::numeric, 3) AS "TimeOffsetSec",
            p.total_power_w AS "TotalPowerW", p.left_power_w AS "LeftPowerW", p.right_power_w AS "RightPowerW",
            p.left_balance_pct AS "LeftBalancePct", p.right_balance_pct AS "RightBalancePct",
            p.cadence_rpm AS "CadenceRPM", p.quality AS "QualityStatus", p.ts AS "RecordedAt"
            FROM pedal_sample p JOIN session s ON s.session_id=p.session_id
            WHERE s.capture_id=%s ORDER BY p.ts""",
        "trainer": """SELECT s.capture_id AS "TestID", s.test_time_sec AS "TestDurationSec",
            round(extract(epoch FROM (t.ts - s.started_at))::numeric, 3) AS "TimeOffsetSec",
            t.distance_km AS "DistanceKm", t.speed_kmh AS "SpeedKmh", t.power_w AS "PowerW",
            t.cadence_rpm AS "CadenceRPM", t.resistance_level AS "ResistanceLevel",
            t.heart_rate_bpm AS "HeartRateBpm", t.quality AS "QualityStatus", t.ts AS "RecordedAt"
            FROM trainer_sample t JOIN session s ON s.session_id=t.session_id
            WHERE s.capture_id=%s ORDER BY t.ts""",
        "baseline": """SELECT s.capture_id AS "TestID", s.test_time_sec AS "TestDurationSec",
            'Baseline reference' AS "RecordType", sc.muscle_label AS "MuscleName",
            b.base_rms_mv AS "BaseRMSmV", b.base_time_sec AS "BaselineMeasurementSec",
            b.action_type AS "BaselineActionType", b.yellow_dev_pct AS "YellowDeviationPct",
            b.red_dev_pct AS "RedDeviationPct", b.quality AS "BaselineQualityStatus", b.created_at AS "CreatedAt"
            FROM session_baseline b JOIN session s ON s.session_id=b.session_id
            LEFT JOIN session_channel sc ON sc.session_id=b.session_id AND sc.channel_no=b.channel_no
            WHERE s.capture_id=%s ORDER BY b.channel_no, b.created_at""",
    }
    statement = queries.get(kind)
    if statement is None or _get_session(session_id) is None:
        abort(404)
    with _connection() as db:
        cursor = db.cursor(); cursor.execute(statement, (session_id,))
        output = io.StringIO(newline="")
        writer = csv.writer(output)
        writer.writerow([column[0] for column in cursor.description])
        writer.writerows(cursor.fetchall())
    payload = output.getvalue().encode("utf-8-sig")
    return send_file(io.BytesIO(payload), mimetype="text/csv; charset=utf-8", as_attachment=True,
                     download_name=f"{kind}-processed-{secure_filename(session_id) or 'session'}.csv")


@analysis_bp.route("/compare", methods=["GET", "POST"])
def compare():
    all_patients = _list_patients()
    patient_id = request.values.get("patient_id", "")
    choices = _list_sessions(patient_id) if patient_id else []
    result = None
    window_rows: list[dict] = []
    charts = None
    early_s, late_s = 30, 30
    if request.method == "POST":
        try:
            early_s, late_s = int(request.form.get("early_s", 30)), int(request.form.get("late_s", 30))
            if not (1 <= early_s <= 600 and 1 <= late_s <= 600):
                raise ValueError
        except ValueError:
            abort(400, "時間窗必須介於 1 到 600 秒。")
        first, second = _get_session(request.form.get("first", "")), _get_session(request.form.get("second", ""))
        if not first or not second or first[0]["patient_id"] != patient_id or second[0]["patient_id"] != patient_id:
            flash("請選擇同一位病人的兩筆不同測試。", "danger")
        elif first[0]["session_id"] == second[0]["session_id"]:
            flash("請選擇兩筆不同測試。", "danger")
        else:
            result = compare_sessions(first[1], second[1])
            window_rows = window_comparison(first[1], second[1], early_s, late_s)
            charts = Markup(comparison_charts(first[1], second[1], result))
    chart_rows = ([{"label": row["label"], "first": row["first"]["median_mv"],
                    "second": row["second"]["median_mv"]} for row in result["channels"]
                   if row["first"]["median_mv"] is not None and row["second"]["median_mv"] is not None]
                  if result else [])
    return render_template("compare.html", patients=all_patients, patient_id=patient_id, choices=choices, result=result,
                           window_rows=window_rows, charts=charts, early_s=early_s, late_s=late_s,
                           comparison_chart_rows=chart_rows)


# Video endpoints live in their own package; importing it registers them on
# analysis_bp. Imported last because it needs the helpers defined above.
from modules.blueprints.analysis.video import routes as _video_routes  # noqa: E402,F401
from modules.blueprints.analysis.video.routes import MAX_VIDEO_UPLOAD_BYTES, VIDEO_UPLOAD_ENDPOINT  # noqa: E402

__all__ = ["analysis_bp", "MAX_VIDEO_UPLOAD_BYTES", "VIDEO_UPLOAD_ENDPOINT"]
