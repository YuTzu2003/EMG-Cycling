"""肌電特徵：每秒 RMS、MDF、MNF，前後段比較與疲勞趨勢。"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import butter, iirnotch, sosfiltfilt, tf2sos, welch

from modules.blueprints.analysis.emg.baseline import load_raw_emg_csv
from modules.blueprints.analysis.emg.change_test import adjust_for_count, change_p_value
from modules.blueprints.analysis.emg.timebase import read_timebase
from modules.blueprints.analysis.video.cycle_emg import muscle_key

FEATURE_NAMES = ("rms_mv", "mnf_hz", "mdf_hz")

MV_PER_VOLT = 1000.0


@dataclass(frozen=True)
class FeatureSettings:

    window_s: float = 0.25
    step_s: float = 0.05
    highpass_hz: float = 20.0
    lowpass_hz: float = 450.0
    notch_hz: float | None = 60.0

    def validate(self, sample_rate_hz: float) -> None:
        nyquist = sample_rate_hz / 2.0
        if not 0 < self.highpass_hz < self.lowpass_hz < nyquist:
            raise ValueError("EMG 濾波截止頻率必須低於 Nyquist 且由低到高排序。")
        if self.notch_hz is not None and not 0 < self.notch_hz < nyquist:
            raise ValueError("Notch 頻率必須低於 Nyquist。")
        if not 0 < self.step_s <= self.window_s:
            raise ValueError("步進必須為正且不大於視窗長度。")


def _clean(values: np.ndarray, fs: float, settings: FeatureSettings) -> np.ndarray:
    """20–450 Hz 帶通加 60 Hz 陷波（零相位），只供離線分析使用。"""
    nyquist = fs / 2.0
    hi = min(settings.lowpass_hz, 0.95 * nyquist)
    sos = butter(4, [settings.highpass_hz, hi], btype="band", fs=fs, output="sos")
    cleaned = sosfiltfilt(sos, values, axis=0)
    if settings.notch_hz and settings.notch_hz < nyquist:
        b, a = iirnotch(settings.notch_hz, Q=30.0, fs=fs)
        cleaned = sosfiltfilt(tf2sos(b, a), cleaned, axis=0)
    return cleaned


def _window_features(window: np.ndarray, fs: float) -> dict[str, np.ndarray]:
    """單一視窗每個通道的 RMS，以及 Welch 頻譜算出的平均頻率 MNF 與中位頻率 MDF。"""
    window = window - window.mean(axis=0)
    nperseg = min(len(window), int(2 ** np.round(np.log2(max(0.128 * fs, 8)))))
    freqs, power = welch(window, fs=fs, nperseg=nperseg, axis=0)
    total = power.sum(axis=0)
    with np.errstate(invalid="ignore", divide="ignore"):
        mnf = (freqs[:, None] * power).sum(axis=0) / total
    half = np.cumsum(power, axis=0) >= total / 2.0
    mdf = np.where(total > 0, freqs[np.argmax(half, axis=0)], np.nan)
    return {"rms_mv": np.sqrt(np.mean(window ** 2, axis=0)), "mnf_hz": mnf, "mdf_hz": mdf}


def extract_features(emg_path: Path, settings: FeatureSettings = FeatureSettings()
                     ) -> dict:
    """以固定視窗切段，計算每段的 RMS 與頻譜的中位、平均頻率；時間與頻率都用實際取樣率。"""
    times, columns, fs = load_raw_emg_csv(emg_path)
    timebase = read_timebase(emg_path)
    times, fs = times * timebase["scale"], fs / timebase["scale"]
    settings.validate(fs)
    channels = list(columns)
    raw = np.column_stack([columns[name] for name in channels]) * MV_PER_VOLT
    cleaned = _clean(raw, fs, settings)

    n_window = max(1, int(round(settings.window_s * fs)))
    n_step = max(1, int(round(settings.step_s * fs)))
    starts = np.arange(0, cleaned.shape[0] - n_window + 1, n_step)
    if len(starts) < 2:
        raise ValueError("EMG 訊號長度不足以計算特徵視窗。")

    per_window = [_window_features(cleaned[s:s + n_window], fs) for s in starts]
    t_center = times[starts] + (n_window - 1) / (2.0 * fs)
    series = {name: np.vstack([pw[name] for pw in per_window]) for name in FEATURE_NAMES}
    return {"channels": channels, "t_center": t_center, "fs": float(fs),
            "timebase": timebase["source"], "series": series, "duration_s": float(times[-1] - times[0])}


def fatigue_trends(features: dict) -> list[dict]:
    """比較騎乘前 1/3 與後 1/3：各特徵平均、RMS 變化率，以及 MDF 前後是否不同的 p 值。"""
    t, duration = features["t_center"], features["duration_s"]
    early, late = t <= duration / 3, t >= duration - duration / 3

    def average(values: np.ndarray) -> float | None:
        return float(np.nanmean(values)) if values.size else None

    rows = []
    for index, channel in enumerate(features["channels"]):
        row: dict = {"channel": channel}
        for name in FEATURE_NAMES:
            column = features["series"][name][:, index]
            row[name] = {"start": average(column[early]), "end": average(column[late])}
        rms = row["rms_mv"]
        rms["percent"] = (100.0 * (rms["end"] - rms["start"]) / rms["start"]
                          if rms["start"] and rms["end"] is not None else None)
        row["mdf_hz"]["p_value"] = change_p_value(t, features["series"]["mdf_hz"][:, index],
                                                  (0, duration / 3), (duration - duration / 3, duration))
        rows.append(row)
    for row, p_value in zip(rows, adjust_for_count([row["mdf_hz"]["p_value"] for row in rows])):
        row["mdf_hz"]["p_value"] = p_value
    return rows


def _rounded(values: np.ndarray, digits: int) -> list:
    return [round(float(value), digits) if np.isfinite(value) else None for value in values]


def emg_fatigue(features: dict, sides: dict, labels: dict) -> dict:
    """把視窗特徵彙整成每秒一點的 RMS 與 MDF。"""
    second = np.floor(features["t_center"]).astype(int)
    keys, counts = np.unique(second, return_counts=True)
    keys = keys[counts >= .5 * counts.max()]
    masks = [second == key for key in keys]
    rms = np.array([np.sqrt(np.nanmean(features["series"]["rms_mv"][mask] ** 2, axis=0)) for mask in masks])
    mdf = np.array([np.nanmean(features["series"]["mdf_hz"][mask], axis=0) for mask in masks])
    channels = [{"channel": column, "muscle": muscle_key(column),
                 "side": sides[column] if sides.get(column) in {"L", "R"} else None,
                 "label": labels[column],
                 "rms_mv": _rounded(rms[:, index], 4), "mdf_hz": _rounded(mdf[:, index], 2)}
                for index, column in enumerate(features["channels"])]
    return {"time_s": _rounded(keys + .5, 2), "channels": channels, "unit_s": 1.0,
            "timebase": features["timebase"], "fs_real_hz": round(features["fs"], 2)}
