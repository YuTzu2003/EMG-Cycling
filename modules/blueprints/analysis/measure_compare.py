"""逐項對照多次測試的量測值：騎乘與功率、肌電強度與疲勞、肌肉在踩踏圈中的位置。

差異一律以第一筆測試為基準計算，角度取圓上較短的一邊。
"""
from __future__ import annotations

import numpy as np

from modules.blueprints.analysis.emg.sensor_mapping import chineseChannelName, loadMappings
from modules.common import finite

# (量測鍵, 顯示名稱, 單位, 小數位)
RIDE_ROWS = (
    ("duration_seconds", "測試長度", "秒", 1),
    ("turns", "曲柄圈數", "圈", 0),
    ("average_cadence_rpm", "平均踏頻", "rpm", 1),
    ("maximum_cadence_rpm", "最高踏頻", "rpm", 1),
    ("average_power_w", "平均功率", "W", 1),
    ("maximum_power_w", "最高功率", "W", 1),
    ("normalized_power_w", "標準化功率", "W", 1),
    ("energy_kj", "做功", "kJ", 2),
    ("average_left_balance_percent", "左側功率占比", "%", 1),
)

# (量測鍵, 區塊標題, 單位, 小數位, 說明)
EMG_ROWS = (
    ("mean_rms_mv", "肌電強度：平均 RMS", "mV", 4, None),
    ("peak_rms_mv", "肌電強度：尖峰 RMS", "mV", 4, None),
    ("active_share", "肌電：肌肉出力的時間占比", "0–1", 3, "以該通道自身的高低振幅推出門檻，算高於門檻的時間比例。"),
    ("mdf_hz", "肌電：出力時的中位頻率", "Hz", 1, None),
    ("mdf_slope_hz_per_min", "肌電：整段中位頻率的變化", "Hz/分", 2, "中位頻率下降是肌肉疲勞的徵兆。"),
)


def _rounded(value, digits: int) -> float | None:
    number = finite(value)
    if number is None:
        return None
    if digits == 0:
        return round(number)
    return round(number, digits) if abs(number) < 1000 else round(number, 1)


def measure_row(name: str, unit: str, values: list, angle: bool = False, digits: int = 3) -> dict:
    """一列量測：各次測試的值，以及第二筆起相對第一筆的差異與變化百分比。"""
    numbers = [_rounded(value, digits) for value in values]
    differences: list[dict | None] = [None]
    for number in numbers[1:]:
        if number is None or numbers[0] is None:
            differences.append(None)
            continue
        difference = number - numbers[0]
        if angle:
            difference = (difference + 180.0) % 360.0 - 180.0
        percent = None if angle or abs(numbers[0]) < 1e-9 else 100.0 * difference / abs(numbers[0])
        differences.append({"value": round(difference, digits), "percent": percent})
    return {"name": name, "unit": unit, "cells": numbers, "differences": differences}


def _with_values(rows: list[dict]) -> list[dict]:
    return [row for row in rows if any(value is not None for value in row["cells"])]


def _labels(tests: list[dict], key: str) -> list[str]:
    """各次測試出現過的肌肉名稱，保留第一次出現的順序。"""
    names: list[str] = []
    for test in tests:
        names += [name for name in test.get(key) or {} if name not in names]
    return names


def emg_levels(document: dict) -> dict:
    """逐通道的振幅與出力時間占比，直接用已存好的 RMS 序列計算，不重算原始訊號。"""
    mappings = loadMappings()
    series: dict[str, list[float]] = {}
    for point in document.get("emg") or ():
        value = finite(point.get("rms_mv"))
        if value is not None:
            series.setdefault(str(point["slot"]), []).append(value)
    levels = {}
    for slot, values in series.items():
        label = chineseChannelName("", mappings, document["channels"].get(slot) or {},
                                   fallback=f"未設定肌肉（S{slot}）")
        rms = np.array(values, dtype=float)
        low, high = np.percentile(rms, [10, 95])
        levels[label] = {"mean_rms_mv": float(rms.mean()),
                         "peak_rms_mv": float(np.percentile(rms, 99)),
                         "active_share": float((rms > low + .3 * (high - low)).mean())}
    return levels


def _cycle_label(row: dict) -> str:
    """逐圈 EMG 報告的肌肉名稱，和其他區塊一樣用中文名。"""
    return row.get("location_zh") or row.get("channel_label") or row.get("channel") or ""


def cycle_features(report: dict | None) -> dict:
    """逐圈 EMG 報告裡的中位頻率與其變化，踩踏中才計入。"""
    values: dict[str, dict] = {}
    for row in (report or {}).get("summary") or ():
        label = _cycle_label(row)
        if label:
            values[label] = {"mdf_slope_hz_per_min": finite(row.get("mdf_slope_hz_per_min"))}
    cycles: dict[str, list[float]] = {}
    for row in (report or {}).get("cycles") or ():
        label = _cycle_label(row)
        value = finite(row.get("mdf_hz"))
        if label and value is not None:
            cycles.setdefault(label, []).append(value)
    for label, found in cycles.items():
        values.setdefault(label, {})["mdf_hz"] = sum(found) / len(found)
    return values


def bursts_by_angle(profiles: list[dict]) -> dict:
    """由逐圈 EMG 的角度曲線算出活動中心角度與鎖相強度（0–1）。"""
    curves: dict[str, list[tuple[float, float]]] = {}
    for point in profiles or ():
        if point.get("phase") != "all":
            continue
        angle, value = finite(point.get("angle_deg")), finite(point.get("mean_percent"))
        label = _cycle_label(point)
        if angle is None or value is None or not label:
            continue
        curves.setdefault(label, []).append((angle, value))
    bursts = {}
    for label, points in curves.items():
        points.sort()
        angles = np.radians([angle for angle, _ in points])
        weights = np.array([value for _, value in points], dtype=float)
        weights = np.clip(weights - weights.min(), 0, None)
        if weights.sum() <= 0:
            continue
        vector = (weights * np.exp(1j * angles)).sum() / weights.sum()
        bursts[label] = {"centre_deg": float(np.degrees(np.angle(vector)) % 360),
                         "sharpness": float(abs(vector)),
                         "curve": [[angle, value] for angle, value in points]}
    return bursts


def measure_groups(tests: list[dict]) -> list[dict]:
    """tests 為每次測試的量測（ride、emg、burst）；回傳可直接列表顯示的量測群組。"""
    groups = []
    rows = _with_values([measure_row(name, unit, [(test.get("ride") or {}).get(key) for test in tests], digits=digits)
                         for key, name, unit, digits in RIDE_ROWS])
    if rows:
        groups.append({"title": "騎乘、踏頻與功率", "rows": rows, "note": None})

    muscles = _labels(tests, "emg")
    for key, title, unit, digits, note in EMG_ROWS:
        rows = _with_values([measure_row(label, unit, [((test.get("emg") or {}).get(label) or {}).get(key)
                                                       for test in tests], digits=digits) for label in muscles])
        if rows:
            groups.append({"title": title, "rows": rows, "note": note})

    bursts = _labels(tests, "burst")
    rows = _with_values([measure_row(label, "°", [((test.get("burst") or {}).get(label) or {}).get("centre_deg")
                                                  for test in tests], angle=True, digits=1) for label in bursts])
    if rows:
        groups.append({"title": "每條肌肉在踩踏圈中最用力的位置", "rows": rows,
                       "note": "活動中心的踩踏角度（0° = 該肌肉同側腳的最高點）；差異取圓上較短的一邊。"})
    rows = _with_values([measure_row(label, "0–1", [((test.get("burst") or {}).get(label) or {}).get("sharpness")
                                                    for test in tests], digits=2) for label in bursts])
    if rows:
        groups.append({"title": "肌肉出力與踩踏圈的綁定程度", "rows": rows,
                       "note": "接近 0：和踩踏無關；約 0.3 以上：在圈中固定位置有明顯的出力。"})
    return groups


def angle_curves(tests: list[dict]) -> list[dict]:
    """每條肌肉一張圖：各次測試的 EMG 角度曲線疊在一起。"""
    charts = []
    for index, label in enumerate(_labels(tests, "burst")):
        series = [((test.get("burst") or {}).get(label) or {}).get("curve") for test in tests]
        if sum(1 for curve in series if curve) < 2:
            continue
        charts.append({"id": f"angle-profile-{index}", "title": label, "unit": "% 最大值",
                       "axis": "踩踏角度（°，0° = 同側腳最高點）", "series": series})
    return charts
