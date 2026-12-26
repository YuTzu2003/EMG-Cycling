"""單次測試的摘要：各通道 RMS 統計、前後段變化、訓練器數據與阻力區段。"""
from __future__ import annotations

import math
from bisect import bisect_left
from collections import defaultdict
from datetime import datetime
from statistics import mean

from modules.common import LOCAL_TIMEZONE, finite


def compare_rms(current_mv, baseline_mv) -> dict:
    """EMG 與基準值的差、百分比與倍數；基準值缺少或過低時不做除法。"""
    current, baseline = finite(current_mv), finite(baseline_mv)
    quality = ("EMG 資料不足" if current is None else "無基準值" if baseline is None
               else "基準值過低" if baseline <= 1e-9 else "有效")
    if quality != "有效":
        return {"delta_mv": None, "percent": None, "normalized": None, "quality": quality}
    delta = current - baseline
    return {"delta_mv": delta, "percent": 100 * delta / baseline,
            "normalized": current / baseline, "quality": quality}


# 與基準相差多少百分比要標成黃色、紅色；基準值有另外設定時以設定為準。
YELLOW_DEVIATION_PCT = 20.0
RED_DEVIATION_PCT = 40.0


def deviation_limits(baseline: dict | None) -> tuple[float, float]:
    baseline = baseline or {}
    return (finite(baseline.get("yellow_dev_pct")) or YELLOW_DEVIATION_PCT,
            finite(baseline.get("red_dev_pct")) or RED_DEVIATION_PCT)


def deviation_level(percent: float | None, baseline: dict | None) -> str | None:
    """依偏離基準的大小（不分高低）分成 green／yellow／red；沒有百分比時回傳 None。"""
    if percent is None:
        return None
    yellow, red = deviation_limits(baseline)
    return "red" if abs(percent) >= red else "yellow" if abs(percent) >= yellow else "green"


def new_session(subject: dict, baselines: dict, sample_rate_hz: float | None = None) -> dict:
    return {"subject": subject, "baselines": baselines, "sample_rate_hz": sample_rate_hz,
            "started_at": datetime.now(LOCAL_TIMEZONE).strftime("%Y-%m-%d %H:%M:%S"),
            "emg": [], "pedal": [], "trainer": [], "warnings": []}


def add_point(session: dict, stream: str, point: dict) -> None:
    """加入一筆取樣；時間無效就略過，數值欄的 NaN 與無限大存成 None。"""
    time_s = finite(point.get("time_s"))
    if time_s is None or time_s < 0:
        return
    session[stream].append({key: finite(value) if isinstance(value, float) else value
                            for key, value in point.items()
                            if value is None or isinstance(value, (str, int, float))})


def percentile(values, fraction: float) -> float | None:
    ordered = sorted(values)
    if not ordered:
        return None
    position = fraction * (len(ordered) - 1)
    low, high = math.floor(position), math.ceil(position)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _stats(values):
    numbers = [number for value in values if (number := finite(value)) is not None]
    return {"mean": mean(numbers) if numbers else None,
            "max": max(numbers) if numbers else None,
            "p95": percentile(numbers, 0.95),
            "count": len(numbers)}


def peak_envelope(rows: list[dict], window_s: float = 1.0) -> list[tuple[float, float]]:
    """每個時間窗只留最大 RMS 與其時間，供包絡線圖使用。"""
    samples = sorted(
        ((time_s, value) for row in rows
         if (time_s := finite(row.get("time_s"))) is not None
         and (value := finite(row.get("rms_mv"))) is not None),
        key=lambda point: point[0],
    )
    if not samples:
        return []
    window_start = samples[0][0]
    peak_time, peak_value = samples[0]
    envelope = []
    for time_s, value in samples[1:]:
        while time_s >= window_start + window_s:
            envelope.append((peak_time, peak_value))
            window_start += window_s
            peak_time, peak_value = time_s, value
        if value > peak_value:
            peak_time, peak_value = time_s, value
    envelope.append((peak_time, peak_value))
    return envelope


def _nearest(rows: list[dict], times: list[float], time_s: float, max_gap_s: float = 2.0):
    if not rows or time_s < times[0] - 0.5 or time_s > times[-1] + 0.5:
        return None
    index = bisect_left(times, time_s)
    candidates = rows[max(0, index - 1):index + 1]
    nearest = min(candidates, key=lambda row: abs(float(row["time_s"]) - time_s))
    return nearest if abs(float(nearest["time_s"]) - time_s) <= max_gap_s else None


def analyze(session: dict) -> dict:
    """以秒為單位對齊各資料流，彙整 EMG、訓練器統計與阻力區段。"""
    streams = {name: sorted(session.get(name, []), key=lambda row: row["time_s"])
               for name in ("emg", "pedal", "trainer")}
    emg, trainer_rows = streams["emg"], streams["trainer"]
    duration = max((float(row["time_s"]) for rows in streams.values() for row in rows), default=0.0)

    channels, invalid = defaultdict(list), defaultdict(set)
    for row in emg:
        slot = str(row.get("slot", ""))
        channels[slot].append(row)
        if row.get("quality") != "有效":
            invalid[slot].add(str(row.get("quality", "資料不足")))

    third = duration / 3
    summary = {}
    for slot in sorted(channels):
        rows = [row for row in channels[slot] if finite(row.get("rms_mv")) is not None]
        if not rows and slot not in invalid:
            continue
        summary[slot] = {"rms_mv": _stats(row.get("rms_mv") for row in rows),
                         "comparison": _stats(row.get("delta_mv") for row in rows),
                         "early_rms_mv": _stats(row["rms_mv"] for row in rows if row["time_s"] <= third)["mean"],
                         "late_rms_mv": _stats(row["rms_mv"] for row in rows
                                               if row["time_s"] >= duration - third)["mean"],
                         "quality": sorted(invalid[slot])}
    trainer = {key: _stats(row.get(key) for row in trainer_rows)
               for key in ("resistance_level", "resistance_native_commanded", "resistance_native_reported",
                           "power_watts", "speed_kph", "cadence_rpm", "heart_rate_bpm",
                           "session_distance_meters", "energy_kcal")}

    # 每秒各取最接近的 EMG 與訓練器取樣；兩者都有資料時，依回報阻力分段。
    overlap = bool(emg and trainer_rows) and (
        max(emg[0]["time_s"], trainer_rows[0]["time_s"]) <= min(emg[-1]["time_s"], trainer_rows[-1]["time_s"]))
    levels, aligned = defaultdict(list), False
    if overlap:
        times = {slot: [float(row["time_s"]) for row in rows] for slot, rows in channels.items()}
        emg_times, trainer_times = ([float(row["time_s"]) for row in rows] for rows in (emg, trainer_rows))
        for second in range(min(int(duration) + 1, 7201)):
            trainer_row = _nearest(trainer_rows, trainer_times, second)
            if trainer_row is None or _nearest(emg, emg_times, second) is None:
                continue
            aligned = True
            level = finite(trainer_row.get("resistance_native_reported"))
            if level is not None and any(_nearest(rows, times[slot], second) for slot, rows in channels.items()):
                levels[level].append(trainer_row)
    segments = [{"resistance": level, "seconds": len(rows),
                 "power_w": _stats(row.get("power_watts") for row in rows)["mean"],
                 "cadence_rpm": _stats(row.get("cadence_rpm") for row in rows)["mean"]}
                for level, rows in sorted(levels.items())]

    warnings = list(session.get("warnings", []))
    warnings += [message for name, message in (("emg", "沒有 EMG 資料"), ("pedal", "沒有踏板資料"),
                                               ("trainer", "沒有阻力計資料")) if not streams[name]]
    if emg and trainer_rows and not aligned:
        warnings.append("EMG 與阻力計沒有可對齊的重疊時間")
    for slot, problems in invalid.items():
        if slot.isdigit():
            warnings += [f"S{int(slot):02d}：{problem}" for problem in problems]
    return {"duration_s": duration, "emg": summary, "trainer": trainer,
            "resistance_segments": segments, "warnings": sorted(set(warnings))}
