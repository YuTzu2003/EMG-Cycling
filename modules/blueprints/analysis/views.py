from __future__ import annotations
import csv
import io
import json
import math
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
from modules.services.analysis_cache import load_angle as _load_cached_angle, save_angle as _save_cached_angle
from modules.services import video_store
from modules.services.normalized_sessions import (
    delete as _normalized_delete,
    get_file as _normalized_get_file,
    list_files as _normalized_list_files,
    list_sessions as _normalized_list_sessions,
    load_session as _normalized_load_session,
    replace as _normalized_replace,
    save as _normalized_save,
)
from modules.blueprints.analysis.emg.sensor_mapping import loadMappings, matchesCsvColumn, recordingChannelSides
from modules.blueprints.analysis.emg.importers import attach_pedal_csv, import_emg_csv
from modules.blueprints.analysis.pedal.angle_emg import AngleSettings, analyze_angle_emg
from modules.blueprints.analysis.pedal.analysis import (
    analyze_pedal_records, pedal_summary_lines, summarize_pedal_records,
)
from modules.blueprints.analysis.emg.session_analysis import add_point, analyze, new_session, peak_envelope, summary_lines
from modules.blueprints.analysis.emg.session_compare import compare_sessions, comparison_charts
from modules.blueprints.analysis.emg.visuals import angle_profile_charts, feature_report, cycle_report, continuous_report
from modules.blueprints.analysis.emg.features import (
    FeatureSettings, extract_features, fatigue_trends, mains_rate_check, quality_report)
from modules.blueprints.analysis.pedal.cycle_emg import CycleSettings, analyze_cycle_emg
from modules.blueprints.analysis.pedal.continuous_emg import ContinuousSettings, analyze_continuous_emg
from modules.blueprints.analysis.pdf_report import build_session_pdf
from modules.services.browser_pdf import render_pdf as _render_browser_pdf

ROOT = Path(__file__).resolve().parents[3]
analysis_bp = Blueprint("analysis", __name__, template_folder="templates")

REPORT_SECTIONS = (
    ("pedal", "踏板分析"), ("emg", "肌電分析"),
    ("angle_overview", "角度：分析重點"), ("angle_fatigue", "角度：疲勞變化"),
    ("angle_muscle", "角度：肌肉曲線"),
    ("angle_phase", "角度：指定角度"), ("angle_heatmap", "角度：全肌肉熱圖"),
    ("angle_profiles", "角度：肌肉角度曲線"), ("angle_polar", "角度：圓形角度圖"),
    ("angle_cycle8", "角度：逐圈 8 角度"),
)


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
        phase = max(0, min(359, int(request.form.get("report_phase", 0))))
    except (TypeError, ValueError):
        return {"error": "踩踏相位設定不正確。"}, 400
    try:
        pdf = _render_browser_pdf(current_app._get_current_object(), report_path,
                                  session_cookie=request.cookies.get(current_app.config["SESSION_COOKIE_NAME"]), phase=phase)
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
    for point in document.get("emg", []):
        try:
            time_s, rms = float(point["time_s"]), float(point["rms_mv"])
        except (KeyError, TypeError, ValueError):
            continue
        slot = str(point.get("slot", ""))
        channel = document.get("channels", {}).get(slot, {})
        name = channel.get("mapping_name") or channel.get("label") or f"S{slot}"
        grouped.setdefault(str(name), []).append([time_s, rms])
    return [{"name": name, "data": values[::max(1, len(values) // 1200)]}
            for name, values in sorted(grouped.items())]


def _emg_ride_charts(document: dict, result: dict) -> tuple[list[dict], list[dict]]:
    """Match the Qt ride view: RMS mean/peak bars and one-second peak envelopes."""
    channels = document.get("channels", {})
    bars: list[dict] = []
    envelopes: list[dict] = []
    for slot in sorted(result.get("emg", {}), key=lambda value: int(value) if str(value).isdigit() else str(value)):
        stats = result["emg"][slot].get("rms_mv", {})
        if stats.get("mean") is None:
            continue
        label = channels.get(str(slot), {}).get("label") or channels.get(str(slot), {}).get("mapping_name") or f"S{slot}"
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





def _detail_angle_settings(emg_path: Path, pedal_path: Path, duration_s: float | None = None,
                           default_crank_angle: float = 17.6) -> AngleSettings:
    """Read the Qt-equivalent angle options submitted by the detail-page modal.

    ``default_crank_angle`` is the crank-event-to-TDC angle used when the user has
    not overridden it: the configured 17.6 degree reference."""
    values = request.args
    custom = values.get("angle_settings") == "1"
    automatic_range = not custom or values.get("angle_automatic_range") == "on"
    if automatic_range:
        duration = float(duration_s or 0)
        if duration <= 0:
            # Fallback for older database rows that have no rebuilt streams.
            with emg_path.open(encoding="utf-8-sig", newline="") as stream:
                emg_duration = max((float(row.get("time_seconds", 0) or 0) for row in csv.DictReader(stream)), default=0)
            with pedal_path.open(encoding="utf-8-sig", newline="") as stream:
                reader = csv.DictReader(stream)
                time_column = "t_session_s" if "t_session_s" in (reader.fieldnames or ()) else "session_seconds"
                pedal_duration = max((float(row.get(time_column, 0) or 0) for row in reader), default=0)
            duration = min(emg_duration, pedal_duration)
        if duration < 35:
            raise ValueError("角度分析至少需要 35 秒的共同 EMG 與踏板資料。")
        midpoint = round(5.0 + (duration - 5.0) / 2.0, 2)
        start, end = (5.0, midpoint), (midpoint, round(duration, 2))
    else:
        start = (float(values.get("angle_start_a", 5)), float(values.get("angle_start_b", 65)))
        end = (float(values.get("angle_end_a", 240)), float(values.get("angle_end_b", 300)))
    try:
        crank_angle = float(values.get("angle_crank_event_deg", default_crank_angle))
    except (TypeError, ValueError):
        crank_angle = default_crank_angle
    if not 0 <= crank_angle < 360:
        crank_angle = default_crank_angle
    return AngleSettings(start=start, end=end,
                         scale=None if (not custom or values.get("angle_auto_scale") == "on") else float(values.get("angle_scale", 1)),
                         offset_s=None if custom and values.get("angle_auto_offset") == "on" else float(values.get("angle_offset_s", 0)),
                         crank_event_angle_deg=crank_angle)


def _resolve_crank_angle(session_id: str, values) -> float:
    """Single source of truth for the crank-event angle every angle analysis uses.

    Priority: an explicit, valid request override, else the 17.6 degree default. Accepts the new parameter name
    ``crank_event_angle_deg`` and, temporarily, the legacy ``angle_crank_event_deg``."""
    raw = values.get("crank_event_angle_deg", values.get("angle_crank_event_deg"))
    if raw is not None:
        try:
            v = float(raw)
            if 0 <= v < 360:
                return v
        except (TypeError, ValueError):
            pass
    return 17.6


def _angle_chart_payload(result: dict | None) -> dict | None:
    """Serialize the exact Qt angle-analysis frames for browser charts.

    ``DataFrame.to_json`` deliberately converts NaN/Infinity to JSON null, so a
    partial channel never prevents the complete report from rendering.
    """
    if result is None:
        return None

    def records(name: str) -> list[dict]:
        return json.loads(result[name].to_json(orient="records"))

    return {
        "summary": records("summary"),
        "profiles": records("profiles"),
        "cycles": records("cycles"),
        "bins": int(result["settings"]["bins"]),
        "angle_label": result["sync"]["angle_label"],
    }


def _qt_angle_report(result: dict) -> dict:
    """Build the same text and table values as the Qt angle report."""
    rows = result["summary"].sort_values(["side", "location_zh", "channel_label"])
    sync, settings = result["sync"], result["settings"]
    top_rms = rows.loc[rows.rms_change_percent.idxmax()]
    lowest_mdf = rows.loc[rows.mdf_change_hz.idxmin()]
    rms_up = int((rows.rms_change_percent > 0).sum())
    mdf_down = int((rows.mdf_change_hz < 0).sum())
    calibration = "已校正角度" if sync["angle_calibrated"] else "相對踩踏相位"
    sync_rows = [
        ("角度基準", f'{sync["angle_label"]}（{calibration}）'),
        ("有效踩踏圈", f'{sync["valid_cycles"]} 圈'),
        ("分析區間", f'前段 {settings["start"][0]:g}–{settings["start"][1]:g} 秒；後段 {settings["end"][0]:g}–{settings["end"][1]:g} 秒'),
        ("EMG 時鐘同步", f'{sync["state"]}｜比例 {sync["scale"]:.5f}；起點偏移 {sync["offset_s"]:+.3f} 秒'),
        ("側別來源", sync.get("side_source", "目前設定")),
    ]
    highlights = [
        ("RMS 上升通道", f"{rms_up}/{len(rows)}"),
        ("MDF 下降通道", f"{mdf_down}/{len(rows)}"),
        ("最大 RMS 變化", f"{top_rms.location_zh} ({top_rms.channel_label}) {top_rms.rms_change_percent:+.1f}% ({top_rms.rms_mv_start:.3f} → {top_rms.rms_mv_end:.3f} mV)"),
        ("最大 MDF 下降", f"{lowest_mdf.location_zh} ({lowest_mdf.channel_label}) {lowest_mdf.mdf_change_hz:+.1f} Hz ({lowest_mdf.mdf_start:.1f} → {lowest_mdf.mdf_end:.1f} Hz)"),
    ]
    # Weak-signal cue: normalization reference below ~10 µV = 0.01 mV; well under
    # a healthy burst, so the % profile gets noisy.
    weak = rows[rows.norm_mv < 0.01]
    limitations = []
    if not sync["angle_calibrated"]:
        limitations.append("目前為相對踩踏相位；若要解釋 TDC 絕對角度，需加入可重現的影片或曲柄同步校正。")
    limitations.extend((
        "每條肌肉以自身 99 百分位正規化；可比較同一肌肉的時間變化，不可跨肌肉排名出力。",
        "EMG 振幅不等於肌力、力矩或踩踏效率；必須與踩板功率、動作影片一起解釋。",
    ))
    if not weak.empty:
        labels = "、".join(f"{row.location_zh} ({row.channel_label})" for row in weak.itertuples())
        limitations.append(f"訊號偏弱、需謹慎解讀：{labels}。")
    channels = []
    comparison = []
    for row in rows.itertuples():
        rms_up_channel, mdf_down_channel = row.rms_change_percent > 0, row.mdf_change_hz < 0
        hint = ("RMS↑、MDF↓：疲勞相關趨勢" if rms_up_channel and mdf_down_channel else
                "RMS↑；MDF未下降" if rms_up_channel else
                "MDF↓；RMS未上升" if mdf_down_channel else "前後變化不一致")
        channels.append((f"{row.location_zh} / {row.channel_label}",
                         f"{row.rms_mv_start:.3f} → {row.rms_mv_end:.3f}", f"{row.rms_change_percent:+.1f}%",
                         f"{row.mdf_start:.1f} → {row.mdf_end:.1f}", f"{row.peak_angle_shift:+.0f}°", hint))
        comparison.append((f"{row.location_zh} · {row.channel_label}", str(row.n_start), str(row.n_end),
                           f"{row.rms_mv_start:.3f}", f"{row.rms_mv_end:.3f}", f"{row.rms_change_percent:+.1f}",
                           f"{row.peak_angle_start:.0f}", f"{row.peak_angle_end:.0f}",
                           f"{row.peak_angle_shift:+.0f}", f"{row.mdf_change_hz:+.1f}"))
    return {"sync": sync_rows,
            "mapping": [(row.location_zh, row.channel_label) for row in rows.itertuples()],
            "highlights": highlights, "channels": channels,
            "comparison": comparison, "comparison_channels": list(rows.channel),
            "limitations": limitations}


def window_comparison(first: dict, second: dict, early_s: int, late_s: int) -> list[dict]:
    """Calculate each muscle's early and late RMS windows for two sessions."""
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
        rows.append({"label": label, "a_early": pair[0][0], "a_late": pair[0][1],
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
        {"key": "angle", "title": "曲柄角度活化", "description": "依曲柄角度比較肌肉啟動區間、曲線與踩踏圈。",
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


@analysis_bp.get("/sessions/<session_id>")
def session_detail(session_id: str):
    found = _get_session(session_id)
    if found is None:
        abort(404)
    record, document = found
    selected_view = request.args.get("view", "emg")
    legacy_section = selected_view if selected_view in {"cycle", "continuous"} else None
    if selected_view in {"angle", "cycle", "continuous"}:
        selected_view = "combined"
    if selected_view not in {"pedal", "emg", "combined", "files", "video"}:
        abort(404)
    emg_section = request.args.get("emg_section", "overview")
    if emg_section not in {"overview", "features"}:
        emg_section = "overview"
    angle_sections = (
        ("overview", "分析重點"), ("fatigue", "疲勞變化"),
        ("muscle", "肌肉曲線"),
        ("phase", "指定角度"), ("heatmap", "全肌肉熱圖"),
        ("profiles", "肌肉角度曲線"), ("polar", "圓形角度圖"),
        ("cycle8", "逐圈 8 角度"),
        ("cycle", "逐圈 EMG"),
        ("continuous", "連續踏板＋EMG"),
    )
    angle_section = request.args.get("angle_section", legacy_section or "overview")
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
    emg_bars, emg_envelopes = _emg_ride_charts(document, result)
    if selected_view == "emg" and "emg" in source_kinds:
        _attach_waveform_overlay(session_id, document, emg_envelopes)
    pedal_power_series, pedal_cadence_series, pedal_balance_series = _pedal_chart_series(pedal_performance)
    angle_result = None
    qt_angle_report = None
    angle_error = None
    feature_report_html = None
    feature_error = None
    cycle_report_html = None
    cycle_error = None
    continuous_report_html = None
    continuous_error = None
    if selected_view == "combined" and angle_section not in {"cycle", "continuous"} and ({"emg", "pedal"} <= source_kinds or {"emg", "angle"} <= source_kinds):
        try:
            with temporary_files() as temp_path:
                emg_path = temp_path("emg.csv")
                pedal_path = temp_path("pedal.csv")
                emg_path.write_bytes(_get_file(session_id, "emg")[1])
                pedal_path.write_bytes(_get_file(session_id, "angle" if "angle" in source_kinds else "pedal")[1])
                with emg_path.open(encoding="utf-8-sig", newline="") as stream:
                    headers = next(csv.reader(stream), [])
                sides, _ = recordingChannelSides(
                    emg_path, headers, loadMappings(ROOT / "sensor_mapping.json"),
                    document.get("channels", {}),
                )
                emg_duration = max((float(row.get("time_s", 0) or 0) for row in document.get("emg", [])), default=0)
                pedal_duration = max((float(row.get("time_s", 0) or 0) for row in document.get("pedal", [])), default=0)
                shared_duration = min(emg_duration, pedal_duration) if emg_duration and pedal_duration else None
                angle_settings = _detail_angle_settings(emg_path, pedal_path, shared_duration)
                angle_result = _load_cached_angle(session_id, angle_settings)
                if angle_result is None:
                    angle_result = analyze_angle_emg(emg_path, pedal_path, sides, angle_settings)
                    _save_cached_angle(session_id, angle_settings, angle_result)
            qt_angle_report = _qt_angle_report(angle_result)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            angle_error = str(exc)
    if selected_view == "emg" and emg_section == "features":
        if "emg" not in source_kinds:
            feature_error = "這筆測試尚未保存原始 EMG CSV，無法計算肌電特徵。"
        else:
            try:
                emg_file = _get_file(session_id, "emg")
                if emg_file is None:
                    raise ValueError("原始 EMG CSV 不在伺服器上（紀錄存在但檔案遺失），無法計算肌電特徵。")
                with temporary_files() as temp_path:
                    emg_path = temp_path("emg.csv")
                    emg_path.write_bytes(emg_file[1])
                    settings = FeatureSettings()
                    features = extract_features(emg_path, settings)
                    trends = fatigue_trends(features, settings)
                    mains = mains_rate_check(emg_path)
                    quality = quality_report(emg_path, settings)
                # Label every channel with the muscle it was recorded from, so the
                # charts read "右股外側肌" rather than the raw CSV column name. The
                # 16-channel mapping (sensor_mapping.json / defaultMappings) already
                # carries side-specific Chinese names; match each column to it.
                feature_mappings = loadMappings(ROOT / "sensor_mapping.json")
                feature_labels = {
                    column: next((item.chinese_name for item in feature_mappings
                                  if item.chinese_name and matchesCsvColumn(item, column)), None)
                    for column in features["channels"]
                }
                feature_report_html = feature_report(features, trends, mains, feature_labels, quality=quality)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                feature_error = str(exc)
    if selected_view == "combined" and angle_section == "cycle":
        if not ({"emg", "pedal"} <= source_kinds or {"emg", "angle"} <= source_kinds):
            cycle_error = "逐圈分析需要原始 EMG CSV 與踏板 CSV（或校正角度 CSV）。"
        else:
            try:
                emg_file = _get_file(session_id, "emg")
                pedal_file = _get_file(session_id, "angle" if "angle" in source_kinds else "pedal")
                if emg_file is None or pedal_file is None:
                    raise ValueError("原始 EMG 或踏板 CSV 不在伺服器上（紀錄存在但檔案遺失），無法做逐圈分析。")
                with temporary_files() as temp_path:
                    emg_path = temp_path("emg.csv")
                    pedal_path = temp_path("pedal.csv")
                    emg_path.write_bytes(emg_file[1])
                    pedal_path.write_bytes(pedal_file[1])
                    with emg_path.open(encoding="utf-8-sig", newline="") as stream:
                        headers = next(csv.reader(stream), [])
                    sides, _ = recordingChannelSides(
                        emg_path, headers, loadMappings(ROOT / "sensor_mapping.json"),
                        document.get("channels", {}),
                    )
                    cycle_result = analyze_cycle_emg(emg_path, pedal_path, sides, CycleSettings())
                # Re-use the same column→muscle labelling as the EMG-feature tab.
                cycle_mappings = loadMappings(ROOT / "sensor_mapping.json")
                cycle_labels = {
                    name: next((item.chinese_name for item in cycle_mappings
                                if item.chinese_name and matchesCsvColumn(item, name)), None)
                    for name in cycle_result["summary"].channel
                }
                cycle_report_html = cycle_report(cycle_result, cycle_labels)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                cycle_error = str(exc)
    if selected_view == "combined" and angle_section == "continuous":
        if not ({"emg", "pedal"} <= source_kinds or {"emg", "angle"} <= source_kinds):
            continuous_error = "連續分析需要原始 EMG CSV 與踏板 CSV（或校正角度 CSV）。"
        else:
            try:
                emg_file = _get_file(session_id, "emg")
                pedal_file = _get_file(session_id, "angle" if "angle" in source_kinds else "pedal")
                if emg_file is None or pedal_file is None:
                    raise ValueError("原始 EMG 或踏板 CSV 不在伺服器上（紀錄存在但檔案遺失），無法做連續分析。")
                with temporary_files() as temp_path:
                    emg_path = temp_path("emg.csv")
                    pedal_path = temp_path("pedal.csv")
                    emg_path.write_bytes(emg_file[1])
                    pedal_path.write_bytes(pedal_file[1])
                    with emg_path.open(encoding="utf-8-sig", newline="") as stream:
                        headers = next(csv.reader(stream), [])
                    sides, _ = recordingChannelSides(
                        emg_path, headers, loadMappings(ROOT / "sensor_mapping.json"),
                        document.get("channels", {}),
                    )
                    continuous_result = analyze_continuous_emg(emg_path, pedal_path, sides, ContinuousSettings())
                continuous_mappings = loadMappings(ROOT / "sensor_mapping.json")
                continuous_labels = {
                    ch["channel"]: next((item.chinese_name for item in continuous_mappings
                                         if item.chinese_name and matchesCsvColumn(item, ch["channel"])), None)
                    for ch in continuous_result["channels"]
                }
                continuous_report_html = continuous_report(continuous_result, continuous_labels)
            except (ValueError, OSError, KeyError, TypeError) as exc:
                continuous_error = str(exc)
    mappings = loadMappings(ROOT / "sensor_mapping.json")
    mapping_by_code = {mapping.abbreviation.strip().upper(): mapping for mapping in mappings if mapping.abbreviation.strip()}
    emg_channel_names = {}
    emg_baseline_info = {}
    for slot, channel in document.get("channels", {}).items():
        identity = str(channel.get("mapping_name") or "")
        code = identity.rsplit("|", 1)[-1].strip().upper()
        mapping = mapping_by_code.get(code)
        if mapping is None:
            identity_upper = f" {identity.upper()} "
            mapping = next((item for item in mappings if item.abbreviation and
                            item.abbreviation.upper() in identity_upper), None)
        if mapping is None:
            label = str(channel.get("label") or "")
            mapping = next((item for item in mappings if item.chinese_name == label), None)
        emg_channel_names[str(slot)] = (mapping.chinese_name if mapping else
                                        str(channel.get("label") or identity or f"S{slot}"))
        values = [_db_number(point.get("base_rms_mv")) for point in document.get("emg", [])
                  if str(point.get("slot")) == str(slot)]
        applied = next((value for value in values if value is not None), None)
        reference = _db_number((document.get("baselines", {}).get(str(slot)) or {}).get("rms_mv"))
        prior = document.get("prior_baselines", {}).get(str(slot)) or {}
        emg_baseline_info[str(slot)] = {"applied": applied, "reference": reference,
                                        "prior": _db_number(prior.get("rms_mv")),
                                        "prior_date": str(prior.get("recorded_at") or "")[:10]}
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
    angle_chart_payload = _angle_chart_payload(angle_result)
    # Default front/back window shown in the settings modal: mirror the automatic
    # "half-split from 5 s to end" so the displayed times match what analysis uses,
    # even on tabs where the angle report has not been computed yet.
    _emg_duration = max((float(row.get("time_s", 0) or 0) for row in document.get("emg", [])), default=0)
    _pedal_duration = max((float(row.get("time_s", 0) or 0) for row in document.get("pedal", [])), default=0)
    _common_duration = (min(_emg_duration, _pedal_duration) if _emg_duration and _pedal_duration
                        else float(record.get("duration_seconds") or 0))
    angle_default_window = None
    if _common_duration > 5:
        _midpoint = round(5.0 + (_common_duration - 5.0) / 2.0, 2)
        angle_default_window = {"start_a": 5.0, "start_b": _midpoint,
                                "end_a": _midpoint, "end_b": round(_common_duration, 2)}
    return render_template("session_detail.html", record=record, files=files, analysis=result,
                           angle_default_window=angle_default_window,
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
                           emg_channel_names=emg_channel_names, emg_baseline_info=emg_baseline_info, angle_result=angle_result,
                           angle_error=angle_error,
                           angle_chart_payload=angle_chart_payload,
                           angle_query_suffix=angle_query_suffix,
                           session_videos=video_store.present(session_id),
                           qt_angle_report=qt_angle_report,
                           feature_report_html=feature_report_html,
                           feature_error=feature_error, emg_section=emg_section,
                           cycle_report_html=cycle_report_html, cycle_error=cycle_error,
                           continuous_report_html=continuous_report_html, continuous_error=continuous_error)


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
        video_store.purge(session_id)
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
    angle_result = None
    angle_error = None
    kinds = {item["kind"] for item in files}
    if {"emg", "pedal"} <= kinds or {"emg", "angle"} <= kinds:
        try:
            with temporary_files() as temp_path:
                emg_path, pedal_path = temp_path("emg.csv"), temp_path("pedal.csv")
                emg_path.write_bytes(_get_file(session_id, "emg")[1])
                pedal_path.write_bytes(_get_file(session_id, "angle" if "angle" in kinds else "pedal")[1])
                with emg_path.open(encoding="utf-8-sig", newline="") as stream:
                    headers = next(csv.reader(stream), [])
                settings = AngleSettings()
                if request.args.get("angle_export") == "1":
                    with emg_path.open(encoding="utf-8-sig", newline="") as stream:
                        emg_duration = max((float(row.get("time_seconds", 0) or 0)
                                            for row in csv.DictReader(stream)), default=0.0)
                    with pedal_path.open(encoding="utf-8-sig", newline="") as stream:
                        reader = csv.DictReader(stream)
                        time_column = "t_session_s" if "t_session_s" in (reader.fieldnames or ()) else "session_seconds"
                        pedal_duration = max((float(row.get(time_column, 0) or 0)
                                              for row in reader), default=0.0)
                    duration = min(emg_duration, pedal_duration)
                    if duration < 35:
                        raise ValueError("EMG 與踏板共同資料不足 35 秒，無法建立前後段角度分析。")
                    if request.args.get("automatic_range") == "on":
                        midpoint = round(5.0 + (duration - 5.0) / 2.0, 2)
                        start = (5.0, midpoint)
                        end = (midpoint, round(duration, 2))
                    else:
                        start = (float(request.args.get("start_a", 5)), float(request.args.get("start_b", 65)))
                        end = (float(request.args.get("end_a", 240)), float(request.args.get("end_b", 300)))
                    settings = AngleSettings(
                        start=start, end=end, bins=int(request.args.get("bins", 24)),
                        percentile=float(request.args.get("percentile", 99)),
                        scale=None if request.args.get("auto_scale") == "on" else float(request.args.get("scale", 1)),
                        offset_s=None if request.args.get("auto_offset") == "on" else float(request.args.get("offset_s", 0)),
                        crank_event_angle_deg=_resolve_crank_angle(session_id, request.args),
                    )
                    settings.validate()
                sides, _ = recordingChannelSides(
                    emg_path, headers, loadMappings(ROOT / "sensor_mapping.json"),
                    document.get("channels", {}),
                )
                angle_result = analyze_angle_emg(emg_path, pedal_path, sides, settings)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            angle_error = str(exc)
    try:
        pdf = build_session_pdf(record, document, result, pedal_summary=pedal_summary,
                                pedal_performance=pedal_performance, files=files,
                                angle_result=angle_result, angle_error=angle_error)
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


@analysis_bp.get("/sessions/<session_id>/video/<kind>")
def watch_video(session_id: str, kind: str):
    """Stream a stored session video for in-page playback.

    ``conditional=True`` lets Werkzeug answer HTTP Range requests with 206
    partial content; iOS Safari refuses to play a video without it, and it also
    enables smooth seeking on Android and desktop browsers. The file is served
    inline and streamed from disk, so a multi-gigabyte recording is never loaded
    into memory.
    """
    if kind not in video_store.SLOTS:
        abort(404)
    if _get_session(session_id) is None:
        abort(404)
    path = video_store.get_web_path(session_id, kind)
    if path is None:
        abort(404)
    response = send_file(path, mimetype="video/mp4", conditional=True, as_attachment=False)
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "private, no-cache"
    return response


@analysis_bp.get("/sessions/<session_id>/video/<kind>/download")
def download_video(session_id: str, kind: str):
    """Download the playable MP4 under the user's uploaded filename."""
    if kind not in video_store.SLOTS:
        abort(404)
    if _get_session(session_id) is None:
        abort(404)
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
    path = video_store.get_analysis_clip_path(session_id, kind, clip_id)
    if path is None:
        abort(404)
    response = send_file(path, mimetype="video/mp4", conditional=True, as_attachment=False)
    response.headers["Accept-Ranges"] = "bytes"
    response.headers["Cache-Control"] = "private, no-cache"
    return response


# A long GoPro recording can be many gigabytes. This high ceiling is applied
# ONLY to the video-upload endpoint, and it must be set in ``before_request``
# (see modules/blueprints/__init__.py) because the CSRF check reads — and thus
# parses and size-limits — the request body before this view runs. Flask 3.1's
# ``max_content_length = None`` would fall back to the global config, so an
# explicit integer is required. The global MAX_CONTENT_LENGTH that protects
# every other form stays unchanged. 64 GiB; raise if a session can exceed it.
MAX_VIDEO_UPLOAD_BYTES = 64 * 1024 * 1024 * 1024
VIDEO_UPLOAD_ENDPOINT = "analysis.upload_video"


@analysis_bp.post("/sessions/<session_id>/video/<kind>/upload")
def upload_video(session_id: str, kind: str):
    """Supplementary upload: attach (or replace) one camera's video later.

    Stores a single playable file named after the uploaded file and transcodes
    it to a browser-playable copy. The large body limit for this endpoint is
    applied in ``before_request``; the global ``MAX_CONTENT_LENGTH`` guard on
    every other form stays unchanged.
    """
    if kind not in video_store.SLOTS:
        abort(404)
    if _get_session(session_id) is None:
        abort(404)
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
    if kind not in video_store.SLOTS:
        abort(404)
    if _get_session(session_id) is None:
        abort(404)
    status = video_store.slot_status(session_id, kind)
    return jsonify(status or {"slot": kind, "state": "empty"})


@analysis_bp.get("/sessions/<session_id>/video/<kind>/joint-angles")
def video_joint_angles(session_id: str, kind: str):
    """On-demand 2D joint angle analysis for an archived session video."""
    found = _get_session(session_id)
    if found is None or kind not in video_store.SLOTS:
        abort(404)
    path = video_store.get_web_path(session_id, kind)
    if path is None:
        abort(404)
    from modules.blueprints.analysis.pedal.video_joint_angles import analyze_video_angles, estimate_emg_anchor
    try:
        roi = {key: float(request.args[f"roi_{key}"]) for key in ("x", "y", "w", "h")}
        result = analyze_video_angles(path, request.args.get("side", "R"), roi=roi)
        clip_id = video_store.make_analysis_clip(session_id, kind, result["source_start_s"], result["source_end_s"])
        result["clip_url"] = url_for("analysis.watch_analysis_clip", session_id=session_id,
                                     kind=kind, clip_id=clip_id)
        channels = found[1].get("channels", {})
        grouped = {}
        for point in found[1].get("emg", []):
            try:
                slot = str(point["slot"])
                t, rms = float(point["time_s"]), float(point["rms_mv"])
                if math.isfinite(t) and math.isfinite(rms):
                    grouped.setdefault(slot, []).append([round(t, 3), round(rms, 5)])
            except (KeyError, TypeError, ValueError):
                continue
        mappings = loadMappings(ROOT / "sensor_mapping.json")
        mapping_by_code = {item.abbreviation.strip().upper(): item for item in mappings
                           if item.abbreviation.strip() and item.chinese_name.strip()}

        def chinese_muscle_name(slot: str) -> str:
            channel = channels.get(slot, {})
            identity = str(channel.get("mapping_name") or "")
            code = identity.rsplit("|", 1)[-1].strip().upper()
            mapping = mapping_by_code.get(code)
            if mapping:
                return mapping.chinese_name
            label = str(channel.get("label") or "")
            return label if any("\u4e00" <= char <= "\u9fff" for char in label) else f"肌電通道 {slot}"

        result["emg_series"] = [
            {"slot": slot,
             "name": chinese_muscle_name(slot),
             "data": sorted(values)} for slot, values in sorted(grouped.items())
        ]
        result["emg_alignment"] = estimate_emg_anchor(result["cycles"],
                                                        found[1].get("pedal", []), found[1].get("emg", []))
        return jsonify(result)
    except (KeyError, ValueError, OSError, ImportError, RuntimeError) as exc:
        return jsonify({"error": str(exc)}), 422




@analysis_bp.post("/sessions/<session_id>/video/<kind>/delete")
def delete_video(session_id: str, kind: str):
    """Remove one camera's stored video from a test."""
    if kind not in video_store.SLOTS:
        abort(404)
    if _get_session(session_id) is None:
        abort(404)
    if video_store.delete(session_id, kind):
        flash(f"{video_store.SLOT_LABELS[kind]}影片已刪除。", "success")
    elif video_store.has_video(session_id, kind):
        flash("影片目前無法刪除（可能正在播放），請稍後再試。", "danger")
    else:
        flash("找不到可刪除的影片。", "warning")
    return redirect(url_for("analysis.session_detail", session_id=session_id, view="video"))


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


@analysis_bp.route("/sessions/<session_id>/angle", methods=["GET", "POST"])
def angle(session_id: str):
    record = _get_session(session_id)
    if record is None:
        abort(404)
    available = _list_files(session_id)
    kinds = {file["kind"] for file in available}
    result = tables = None
    source_ready = {"emg", "pedal"} <= kinds or {"emg", "angle"} <= kinds
    values = {
        "automatic_range": request.form.get("automatic_range") == "on" if request.method == "POST" else True,
        "start_a": request.form.get("start_a", "5"), "start_b": request.form.get("start_b", "65"),
        "end_a": request.form.get("end_a", "240"), "end_b": request.form.get("end_b", "300"),
        "auto_scale": request.form.get("auto_scale") == "on" if request.method == "POST" else True,
        "scale": request.form.get("scale", "1.0"),
        "auto_offset": request.form.get("auto_offset") == "on" if request.method == "POST" else False,
        "offset_s": request.form.get("offset_s", "0.0"),
        "bins": request.form.get("bins", "24"), "percentile": request.form.get("percentile", "99"),
    }
    error = None
    database_result = None
    if source_ready:
        try:
            with temporary_files() as temp_path:
                emg, pedal = temp_path("emg.csv"), temp_path("pedal.csv")
                emg.write_bytes(_get_file(session_id, "emg")[1])
                pedal.write_bytes(_get_file(session_id, "angle" if "angle" in kinds else "pedal")[1])
                with emg.open(encoding="utf-8-sig", newline="") as stream:
                    headers = next(csv.reader(stream), [])
                    stream.seek(0)
                    reader = csv.DictReader(stream)
                    emg_duration = max((float(row.get("time_seconds", 0) or 0) for row in reader), default=0.0)
                with pedal.open(encoding="utf-8-sig", newline="") as stream:
                    reader = csv.DictReader(stream)
                    time_column = "t_session_s" if "t_session_s" in (reader.fieldnames or ()) else "session_seconds"
                    pedal_duration = max((float(row.get(time_column, 0) or 0) for row in reader), default=0.0)
                duration = min(emg_duration, pedal_duration)
                if duration < 35:
                    raise ValueError("EMG 與踏板共同資料不足 35 秒，無法建立前後段角度分析。")
                if values["automatic_range"]:
                    midpoint = round(5.0 + (duration - 5.0) / 2.0, 2)
                    start, end = (5.0, midpoint), (midpoint, round(duration, 2))
                else:
                    start = (float(values["start_a"]), float(values["start_b"]))
                    end = (float(values["end_a"]), float(values["end_b"]))
                settings = AngleSettings(start=start, end=end, bins=int(values["bins"]),
                                         percentile=float(values["percentile"]),
                                         scale=None if values["auto_scale"] else float(values["scale"]),
                                         offset_s=None if values["auto_offset"] else float(values["offset_s"]),
                                         crank_event_angle_deg=_resolve_crank_angle(session_id, values))
                settings.validate()
                values.update({"start_a": start[0], "start_b": start[1], "end_a": end[0], "end_b": end[1]})
                sides, _ = recordingChannelSides(emg, headers, loadMappings(ROOT / "sensor_mapping.json"), record[1].get("channels", {}))
                result = analyze_angle_emg(emg, pedal, sides, settings)
            tables = {key: Markup(result[key].to_html(index=False, classes="table table-sm data-table", border=0,
                                                      na_rep="—", escape=True)) for key in ("summary", "profiles", "cycles")}
            result["settings_sync_json"] = json.dumps({"settings": result["settings"], "sync": result["sync"]}, ensure_ascii=False, indent=2, default=str)
            result["profile_charts"] = angle_profile_charts(result)
        except (ValueError, OSError, KeyError, TypeError) as exc:
            error = str(exc)
    else:
        error = "這筆測試缺少原始 EMG 與踏板角度或曲柄事件 CSV，無法執行 Qt 原本的逐圈踩踏角度分析。"
    return render_template("angle.html", record=record[0], available=kinds, result=result, tables=tables,
                           settings_values=values, source_ready=source_ready, analysis_error=error,
                           database_result=database_result,
                           can_analyze=source_ready or database_result is not None)




__all__ = ["analysis_bp"]
