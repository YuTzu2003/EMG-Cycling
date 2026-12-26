"""踏板資料：讀取 CSV、功率／踏頻／左右平衡統計，以及 NP、IF、TSS 等訓練指標。"""
from __future__ import annotations

import csv
import math
from collections.abc import Iterable, Mapping
from pathlib import Path

from modules.common import finite

MAX_SESSION_SECONDS = 24 * 60 * 60
# 踏板約每 1.07 秒送出一筆，相鄰兩筆在這個間隔內視為連續，超過才算資料中斷。
MAX_SAMPLE_GAP_S = 3.0


def _number(record: Mapping, key: str) -> float | None:
    return finite(record.get(key))


def _by_time(records: Iterable[Mapping]) -> list[Mapping]:
    rows = [record for record in records if isinstance(record, Mapping)]
    return sorted(rows, key=lambda row: stamp if (stamp := _number(row, "timestamp")) is not None else math.inf)


def load_pedal_csv(path: Path) -> list[dict]:
    """讀取踏板 CSV，統一欄位名稱並換算成相對秒數。"""
    required = {"session_seconds", "timestamp", "crank_revolutions", "crank_event_time"}
    columns = ("power_w", "cadence_rpm", "left_balance_percent",
               "right_balance_percent", "left_power_w", "right_power_w",
               "crank_revolutions", "crank_event_time")
    with path.open("r", newline="", encoding="utf-8-sig") as stream:
        reader = csv.DictReader(stream)
        missing = required - set(reader.fieldnames or ())
        if missing:
            raise ValueError("踏板 CSV 缺少欄位：" + "、".join(sorted(missing)))
        rows = []
        minimum = maximum = None
        for line, source in enumerate(reader, start=2):
            timestamp = finite(source.get("timestamp"))
            session_seconds = finite(source.get("session_seconds"))
            if timestamp is None or session_seconds is None:
                raise ValueError(f"踏板 CSV 第 {line} 行的時間無效。")
            minimum = timestamp if minimum is None else min(minimum, timestamp)
            maximum = timestamp if maximum is None else max(maximum, timestamp)
            if not math.isfinite(maximum - minimum) or maximum - minimum > MAX_SESSION_SECONDS:
                raise ValueError("踏板資料時間範圍不可超過 24 小時。")
            row = {key: finite(source.get(key)) for key in columns}
            row.update(timestamp=timestamp, session_seconds=session_seconds)
            if row["left_balance_percent"] is None and row["right_balance_percent"] is not None:
                row["left_balance_percent"] = 100 - row["right_balance_percent"]
            if row["right_balance_percent"] is None and row["left_balance_percent"] is not None:
                row["right_balance_percent"] = 100 - row["left_balance_percent"]
            rows.append(row)
    if not rows:
        raise ValueError("踏板 CSV 沒有資料列。")
    return rows


def summarize_pedal_records(records: Iterable[Mapping]) -> dict[str, float | int | None]:
    """整段騎乘的平均與最大值；左右平衡只採計確實有踩踏（5 秒內有踏頻）的取樣。"""
    rows = _by_time(records)

    def values(source: list[Mapping], key: str) -> list[float]:
        return [value for row in source if (value := _number(row, key)) is not None]

    def average(numbers: list[float]) -> float | None:
        return sum(numbers) / len(numbers) if numbers else None

    active, last_cadence_at = [], None
    for row in rows:
        stamp, balance = _number(row, "timestamp"), _number(row, "left_balance_percent")
        if (_number(row, "cadence_rpm") or 0) > 0:
            last_cadence_at = stamp
        if ((_number(row, "power_w") or 0) > 0 and balance is not None and 0 <= balance <= 100
                and stamp is not None and last_cadence_at is not None and stamp - last_cadence_at <= 5):
            active.append(row)
    stamps, power, cadence = (values(rows, key) for key in ("timestamp", "power_w", "cadence_rpm"))
    left_balance = average(values(active, "left_balance_percent"))
    return {"sample_count": len(rows),
            "duration_seconds": stamps[-1] - stamps[0] if len(stamps) >= 2 else None,
            "average_power_w": average(power), "maximum_power_w": max(power, default=None),
            "average_cadence_rpm": average(cadence), "maximum_cadence_rpm": max(cadence, default=None),
            "average_left_balance_percent": left_balance,
            "average_right_balance_percent": None if left_balance is None else 100 - left_balance,
            "average_left_power_w": average(values(active, "left_power_w")),
            "average_right_power_w": average(values(active, "right_power_w"))}

def analyze_pedal_records(records: Iterable[Mapping], ftp_w: int) -> dict:
    """以每秒功率計算標準化功率、強度因子、訓練負荷與各功率區間時間。"""
    timed = [row for row in _by_time(records) if _number(row, "timestamp") is not None]
    if not timed:
        return {"series": [], "zones": [], "normalized_power_w": None, "intensity_factor": None,
                "tss": None, "energy_kj": None, "peak_5s_w": None, "peak_60s_w": None}
    span = _number(timed[-1], "timestamp") - _number(timed[0], "timestamp")
    if not math.isfinite(span) or span > MAX_SESSION_SECONDS:
        raise ValueError("踏板資料時間範圍不可超過 24 小時。")
    start = _number(timed[0], "timestamp") or 0.0
    series: list[dict[str, float | None]] = []
    last_cadence: float | None = None
    last_cadence_at: float | None = None
    bins: dict[int, list[float]] = {}
    for row in timed:
        elapsed = max(0.0, (_number(row, "timestamp") or start) - start)
        power = _number(row, "power_w")
        cadence = _number(row, "cadence_rpm")
        if cadence is not None:
            last_cadence = cadence
            last_cadence_at = elapsed
        recent = (power or 0) > 0 and last_cadence_at is not None and elapsed - last_cadence_at <= 5
        series.append({"elapsed_s": elapsed, "power_w": power, "cadence_rpm": last_cadence if recent else None,
                       "left_balance_percent": _number(row, "left_balance_percent")})
        if power is not None:
            bins.setdefault(int(elapsed), []).append(power)

    duration = int(max(point["elapsed_s"] or 0 for point in series))
    samples = [(point["elapsed_s"], point["power_w"]) for point in series if point["power_w"] is not None]
    steps = [(a, b) for a, b in zip(samples, samples[1:]) if 0 < b[0] - a[0] <= MAX_SAMPLE_GAP_S]

    def between_samples(second: int) -> float | None:
        """沒有取樣落在這一秒時，以前後兩筆內插；前後相隔太久就留空。"""
        middle = second + .5
        return next((p0 + (p1 - p0) * (middle - t0) / (t1 - t0)
                     for (t0, p0), (t1, p1) in steps if t0 <= middle <= t1), None)

    power_1s = [sum(bins[second]) / len(bins[second]) if second in bins else between_samples(second)
                for second in range(duration + 1)]
    observed = [value for value in power_1s if value is not None]
    def full_window_means(size: int) -> list[float]:
        means = []
        for index in range(size - 1, len(power_1s)):
            window = power_1s[index - size + 1:index + 1]
            if all(value is not None for value in window):
                means.append(sum(window) / size)
        return means
    rolling = full_window_means(30)
    normalized = (sum(value ** 4 for value in rolling) / len(rolling)) ** 0.25 if rolling else None
    ftp = max(0, int(ftp_w))
    intensity = normalized / ftp if normalized is not None and ftp else None
    coverage = len(observed) / len(power_1s) * 100
    tss = duration / 3600 * intensity ** 2 * 100 if intensity is not None and coverage >= 95 else None
    limits = [0, ftp * .55, ftp * .75, ftp * .90, ftp * 1.05, ftp * 1.20, ftp * 1.50]
    zone_seconds = [0] * 7
    for power in observed:
        zone = next((index for index, limit in enumerate(limits[1:]) if power <= limit), 6)
        zone_seconds[zone] += 1
    names = ("區間 1 主動恢復", "區間 2 耐力", "區間 3 節奏", "區間 4 閾值", "區間 5 最大攝氧量", "區間 6 無氧", "區間 7 神經肌肉爆發力")
    total = max(1, len(observed))
    zones = [{"name": name, "seconds": seconds, "percent": seconds / total * 100,
              "bounds": (f"≤ {limits[1]:.0f} W" if index == 0 else
                         f"> {limits[6]:.0f} W" if index == 6 else
                         f"> {limits[index]:.0f}–{limits[index + 1]:.0f} W")}
             for index, (name, seconds) in enumerate(zip(names, zone_seconds, strict=True))]
    return {"series": series, "zones": zones, "normalized_power_w": normalized,
            "intensity_factor": intensity, "tss": tss, "energy_kj": sum((a[1] + b[1]) / 2 * (b[0] - a[0]) for a, b in steps) / 1000 if samples else None,
            "peak_5s_w": max(full_window_means(5), default=None),
            "peak_60s_w": max(full_window_means(60), default=None)}
