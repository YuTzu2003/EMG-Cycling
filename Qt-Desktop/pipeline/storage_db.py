"""收集端的本機輔助工具（逐秒彙總與識別碼）。

Model B 之後收集端**不連任何資料庫**：原始 CSV 由 StreamWorker 寫在本機，
上傳走 pipeline/uploader.py 的 HTTP API。原本的 SQL Server 連線（DatabaseConfig /
SqlServerStorage / DatabaseWriter）已整批移除。
"""
from __future__ import annotations
from datetime import datetime, timedelta
from threading import Lock
from typing import Any
from uuid import uuid4
import math


def prefixed_id(prefix: str) -> str:
    return f"{prefix}-{uuid4()}"

def _number(value: object) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def quality_code(value: object, default: str = "UNKNOWN") -> str:
    """Translate display text to stable English database quality codes."""
    text = str(value or "").strip()
    codes = {
        "有效": "VALID", "無基準值": "NO_BASELINE", "基準值過低": "BASELINE_TOO_LOW",
        "基準不相容": "BASELINE_INCOMPATIBLE", "EMG 資料不足": "INSUFFICIENT_DATA",
        "估計（總功率 × 平衡）": "VALID", "僅總功率／踏頻": "VALID",
    }
    return codes.get(text, text if text.isupper() else default)


class SecondAggregator:
    """Groups actual received samples by second; it never manufactures samples."""
    def __init__(self, test_id: str, started_at: datetime) -> None:
        self.test_id, self.started_at = test_id, started_at
        self._samples: dict[str, dict[int, list[dict[str, Any]]]] = {"emg": {}, "pedal": {}, "trainer": {}}
        self._lock = Lock()

    def add(self, kind: str, time_s: float, sample: dict[str, Any]) -> list[dict[str, Any]]:
        second = max(0, int(time_s))
        with self._lock:
            bucket = self._samples[kind]
            bucket.setdefault(second, []).append(sample)
            return self._flush_before(kind, second)

    def flush_all(self) -> dict[str, list[dict[str, Any]]]:
        with self._lock:
            return {kind: self._flush_before(kind, 10**9) for kind in self._samples}

    def _flush_before(self, kind: str, current_second: int) -> list[dict[str, Any]]:
        result: list[dict[str, Any]] = []
        bucket = self._samples[kind]
        for second in sorted([key for key in bucket if key < current_second]):
            samples = bucket.pop(second)
            if kind == "emg":
                by_muscle: dict[str, list[dict[str, Any]]] = {}
                for sample in samples:
                    by_muscle.setdefault(sample["muscle_name"], []).append(sample)
                for muscle, values in by_muscle.items():
                    rms = [value for item in values if (value := _number(item.get("rms_mv"))) is not None]
                    if not rms:
                        continue
                    last = values[-1]
                    result.append({"TestID": self.test_id, "TimeOffsetSec": second, "MuscleName": muscle,
                        "AvgRMSmV": sum(rms) / len(rms), "MaxRMSmV": max(rms),
                        "BaseRMSmV": _number(last.get("base_rms_mv")),
                        "DeviationPct": _number(last.get("deviation_pct")),
                        "AlertStatus": last.get("alert_status", "NONE"),
                        "QualityStatus": quality_code(last.get("quality_status"), "UNKNOWN"),
                        "RecordedAt": self.started_at + timedelta(seconds=second)})
            else:
                last = samples[-1]
                def average(key: str) -> float | None:
                    values = [value for item in samples if (value := _number(item.get(key))) is not None]
                    return sum(values) / len(values) if values else None
                base = {"TestID": self.test_id, "TimeOffsetSec": second,
                        "RecordedAt": self.started_at + timedelta(seconds=second)}
                if kind == "pedal":
                    base.update({"TotalPowerW": average("power_w"), "LeftPowerW": average("left_power_w"),
                        "RightPowerW": average("right_power_w"), "LeftBalancePct": average("left_balance_percent"),
                        "RightBalancePct": average("right_balance_percent"), "CadenceRPM": average("cadence_rpm"),
                        "QualityStatus": quality_code(last.get("quality_status"), "UNKNOWN")})
                else:
                    base.update({"DistanceKm": _number(last.get("distance_km")), "SpeedKmh": average("speed_kph"),
                        "PowerW": average("power_w"), "CadenceRPM": average("cadence_rpm"),
                        "QualityStatus": quality_code(last.get("quality_status"), "VALID")})
                result.append(base)
        return result
