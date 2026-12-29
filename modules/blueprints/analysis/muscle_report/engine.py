"""肌群報告流程：讀取 EMG 與影片分析量到的踩踏角度，計算各肌群分數與訊號品質，結果存進測試資料夾的 muscle-report。"""
from __future__ import annotations

import json
import logging
import math
import time
from pathlib import Path
from uuid import uuid4

import numpy as np
import pandas as pd
from scipy.signal import savgol_filter

from modules.blueprints.analysis.emg.features import MV_PER_VOLT
from modules.blueprints.analysis.emg.timebase import emg_timebase
from modules.services import analysis_cache, normalized_sessions, video_store
from modules.services.analysis_cache import session_directory

logger = logging.getLogger(__name__)

REPORT_VERSION = 3
ANGLE_HZ = 25              # 踩踏角度的取樣率
RATE_SOURCES = {"clock_epoch_s": "EMG 檔案的電腦時鐘", "device_rate": "裝置實際取樣率", "file": "EMG 時間欄位"}
SOURCE_KINDS = ("emg", "pedal", "trainer")
FOLDER = "muscle-report"


# ── 儲存位置 ──────────────────────────────────────────────────

def _directory(session_id: str) -> Path:
    return session_directory(session_id) / FOLDER


def pdf_path(session_id: str, name: str) -> Path:
    return _directory(session_id) / name


def _write(path: Path, payload: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_bytes(payload)
        _patiently(lambda: temporary.replace(path))
    finally:
        temporary.unlink(missing_ok=True)


def _patiently(action) -> None:
    """Windows 無法取代或刪除正在傳送給瀏覽器的檔案，稍等後再試。"""
    for attempt in range(20):
        try:
            return action()
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(.25)


def _clean(value):
    """轉成標準 JSON 可用的內容；NaN 與無限大改為 null。"""
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, np.ndarray):
        return _clean(value.tolist())
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, float):
        return round(value, 4) if math.isfinite(value) else None
    return value


def signature(session_id: str) -> dict:
    """報告所依據的檔案、影片分析與對時；任何一個改變，舊報告就不再適用。"""
    slot, video = video_store.latest_video_analysis(session_id) or (None, {})
    alignment = (video_store.load_slot_cycle_report(session_id, slot) or {}).get("alignment") or {}
    return {"version": REPORT_VERSION, "analysis": video.get("analysis_id") or video.get("saved_at"),
            "anchor_s": alignment.get("anchor_s"),
            **{kind: normalized_sessions.source_sha256(session_id, kind) for kind in SOURCE_KINDS}}


def load(session_id: str) -> dict | None:
    """目前仍有效的報告；來源檔案、影片分析或分析版本改變後回傳 None。"""
    try:
        saved = json.loads((_directory(session_id) / "report.json").read_text(encoding="utf-8"))
        if saved["signature"] != _clean(signature(session_id)):
            return None
        version = json.dumps(["muscle-charts-v1", saved["signature"], saved.get("saved_at")], sort_keys=True)
        return analysis_cache.chart_data(session_id, "muscle-report", version, lambda: saved)
    except (OSError, ValueError, KeyError):
        return None


# ── 讀取測試資料 ──────────────────────────────────────────────

def _read_sources(session_id: str) -> dict:
    """EMG 換算成 mV，時間換算成實際秒數；功率優先使用訓練台。"""
    with normalized_sessions.source_paths(session_id, *SOURCE_KINDS) as paths:
        if "emg" not in paths:
            raise ValueError("這筆測試沒有原始 EMG CSV，無法產生肌群報告。")
        tables = {kind: pd.read_csv(path, encoding="utf-8-sig") for kind, path in paths.items()}
    emg = tables["emg"]
    if "time_seconds" not in emg or len(emg) < 1000:
        raise ValueError("EMG CSV 的內容不足，無法產生肌群報告。")
    names = [name for name in emg.columns if name not in {"time_seconds", "clock_epoch_s"}]
    times = emg["time_seconds"].to_numpy(dtype=np.float64)
    timebase = emg_timebase(times, emg["clock_epoch_s"].to_numpy(dtype=np.float64) if "clock_epoch_s" in emg else None)
    fs_file = (len(times) - 1) / (times[-1] - times[0])

    power = None
    for kind, column in (("trainer", "power_watts"), ("pedal", "power_w")):
        if power is None and column in tables.get(kind, ()):
            mean = pd.to_numeric(tables[kind][column], errors="coerce").mean()
            power = round(float(mean)) if math.isfinite(mean) else None
    return {"names": names, "data": emg[names].to_numpy(dtype=np.float64) * MV_PER_VOLT,
            "fs": fs_file / timebase["scale"], "fs_source": RATE_SOURCES[timebase["source"]], "power_w": power}


def _crank_table(session_id: str) -> tuple[dict, dict, pd.DataFrame]:
    """影片分析的結果、對時，以及換成 EMG 時間的踩踏角度與踏頻。"""
    slot, video = video_store.latest_video_analysis(session_id) or (None, None)
    if video is None:
        raise ValueError("請先完成影片分析，才能產生肌群報告。")
    if not video.get("travel"):
        raise ValueError("影片沒有量到完整的踩踏角度，請重新分析影片。")
    cycle_report = video_store.load_slot_cycle_report(session_id, slot) or {}
    if cycle_report.get("emg_sha256") not in (None, normalized_sessions.source_sha256(session_id, "emg")):
        raise ValueError("EMG 檔案已更換，請重新分析影片。")
    alignment = cycle_report.get("alignment") or {}
    if alignment.get("anchor_s") is None:
        raise ValueError("影片與 EMG 尚未對齊，請在「影片分析」調整影片對齊的時間。")
    offset = alignment["anchor_s"] - float(video["source_start_s"])
    measured = np.asarray(video["travel"]["t"], float)
    times = np.arange(measured[0], measured[-1], 1 / ANGLE_HZ)
    right = np.interp(times, measured, np.asarray(video["travel"]["turns"], float) * 360)
    right += 0 if video["side"] == "R" else 180
    # 踩踏角度來自腳踝軌跡，一圈之內的快慢不可靠，所以踏頻取半秒的變化
    cadence = savgol_filter(right, ANGLE_HZ // 2 | 1, 2, deriv=1, delta=1 / ANGLE_HZ) / 6
    placed = {"method": alignment["method"], "uncertainty_s": alignment.get("uncertainty_s"), "video_offset_s": offset,
              "revolutions": (right[-1] - right[0]) / 360}
    return video, placed, pd.DataFrame({"t_s": times + offset, "right_deg": right, "cadence_rpm": cadence})


# ── 完整流程 ──────────────────────────────────────────────────

def build(session_id: str, stage) -> None:
    """依影片分析的踩踏角度計算肌群分數與訊號品質，最後輸出 PDF。"""
    from . import quality, report

    stage("muscle")
    loaded = normalized_sessions.load_session(session_id)
    if loaded is None:
        raise ValueError("找不到這筆測試。")
    record = loaded[0]
    used = signature(session_id)
    video, placed, crank = _crank_table(session_id)
    source = _read_sources(session_id)
    data, fs = source["data"], source["fs"]
    emg_times = np.arange(len(data)) / fs
    if emg_times[-1] < crank["t_s"].iloc[0] + 5 or crank["t_s"].iloc[-1] < 5:
        raise ValueError("影片與 EMG 的時間沒有重疊，無法產生肌群報告。")
    working = _working_channels(data, fs)
    if not working:
        raise ValueError("所有 EMG 通道都沒有訊號，無法產生肌群報告。")
    result, profiles = report.compute(emg_times, data[:, working], [source["names"][index] for index in working], crank)
    if not result["muscles"]:
        raise ValueError("影片中的踩踏圈數不足，無法計算各肌群的踩踏角度。")
    result["power_w"] = source["power_w"]
    window_times, rms = quality.rms_track(data, fs)
    channels = quality.emg_quality(data, fs, rms)
    for name, channel in zip(source["names"], channels):
        channel["name"] = name
    bursts = quality.bursts_by_angle(window_times, rms, source["names"], crank["t_s"].to_numpy(), crank["right_deg"].to_numpy())

    stage("pdf")
    recorded_at = (record["started_at"] or "")[:16]
    info = {"record_key": f"{record['patient_id']}  {recorded_at}", "subject_id": record["patient_id"],
            "recorded_at": recorded_at}
    title = f"{info['record_key']}  ({result['cadence_rpm']} rpm): EMG by crank angle, % of own peak, vs normal"
    images = {"polar": report.figure_polar(result, profiles, title)}
    stability = (video.get("stability") or {}).get("side") or {}
    if stability.get("signals"):
        images["stability"] = report.figure_stability(stability, f"{info['record_key']}: body stability (side view)")
    folder = _directory(session_id)
    folder.mkdir(parents=True, exist_ok=True)
    # 每次使用新檔名，舊 PDF 正在下載時也不會影響這次結果
    pdf_name = f"report-{uuid4().hex}.pdf"
    try:
        report.build_pdf(result, placed, stability, images, pdf_path(session_id, pdf_name), info)
    except Exception:  # PDF 失敗不影響網頁上的分析結果
        logger.exception("Muscle report PDF failed for %s", session_id)
        pdf_name = None

    _write(folder / "report.json", json.dumps(_clean({
        "signature": used, "saved_at": time.time(), "pdf": pdf_name, "result": result, "sync": placed,
        "profiles": {name: {"measured": 100 * item["prof10"] / max(item["prof10"].max(), 1e-9), "normal": item["norm"]}
                     for name, item in profiles.items()},
        "quality": {"fs": fs, "fs_source": source["fs_source"], "channels": channels, "bursts": bursts},
    }), ensure_ascii=False, allow_nan=False).encode("utf-8"))
    _remove_old_files(folder, {"report.json", pdf_name})


def _working_channels(data, fs: float) -> list[int]:
    """有訊號的通道；開頭 15 秒內有整秒沒有變化時，放鬆基準可能是 0，無法計算倍數。"""
    second = int(fs)
    head = data[:15 * second]
    parts = [head[start:start + second] for start in range(second, len(head) - second + 1, second)] or [data]
    return [index for index in range(data.shape[1]) if all(np.std(part[:, index]) >= 1e-6 for part in parts)]


def _remove_old_files(folder: Path, keep: set[str | None]) -> None:
    for path in folder.iterdir():
        if path.name not in keep:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.info("舊報告使用中，下次產生時再清除：%s", path.name)
