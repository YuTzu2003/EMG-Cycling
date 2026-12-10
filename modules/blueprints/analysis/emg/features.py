from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.signal import butter, iirnotch, sosfiltfilt, tf2sos, welch
from scipy.stats import linregress, mannwhitneyu

from modules.blueprints.analysis.emg.baseline import load_raw_emg_csv

FEATURE_NAMES = ("rms_mv", "mav_mv", "wl", "zc", "mnf_hz", "mdf_hz")

# Features whose value is expected to FALL with fatigue; the others rise.
SPECTRAL_FEATURES = ("mnf_hz", "mdf_hz")

MV_PER_VOLT = 1000.0


@dataclass(frozen=True)
class FeatureSettings:
    """How the sliding window is cut and the band it is filtered to.

    The defaults match the course material: a 250 ms window stepped every
    50 ms, a 20-450 Hz band-pass and a mains notch.  ``start_s``/``end_s`` are
    the two comparison windows (seconds from the start of the ride); ``None``
    means "the first/last third", chosen once the duration is known.
    """

    window_s: float = 0.25
    step_s: float = 0.05
    highpass_hz: float = 20.0
    lowpass_hz: float = 450.0
    notch_hz: float | None = 60.0
    start_s: tuple[float, float] | None = None
    end_s: tuple[float, float] | None = None

    def validate(self, sample_rate_hz: float) -> None:
        nyquist = sample_rate_hz / 2.0
        if not 0 < self.highpass_hz < self.lowpass_hz < nyquist:
            raise ValueError("EMG 濾波截止頻率必須低於 Nyquist 且由低到高排序。")
        if self.notch_hz is not None and not 0 < self.notch_hz < nyquist:
            raise ValueError("Notch 頻率必須低於 Nyquist。")
        if not 0 < self.step_s <= self.window_s:
            raise ValueError("步進必須為正且不大於視窗長度。")


def _clean(values: np.ndarray, fs: float, settings: FeatureSettings) -> np.ndarray:
    """Zero-phase band-pass + optional mains notch, one column per channel."""
    nyquist = fs / 2.0
    hi = min(settings.lowpass_hz, 0.95 * nyquist)
    sos = butter(4, [settings.highpass_hz, hi], btype="band", fs=fs, output="sos")
    cleaned = sosfiltfilt(sos, values, axis=0)
    if settings.notch_hz and settings.notch_hz < nyquist:
        b, a = iirnotch(settings.notch_hz, Q=30.0, fs=fs)
        cleaned = sosfiltfilt(tf2sos(b, a), cleaned, axis=0)
    return cleaned


def _window_features(window: np.ndarray, fs: float) -> dict[str, np.ndarray]:
    """The six features for one window, shape (n_samples, n_channels) -> per channel."""
    window = window - window.mean(axis=0)
    rms = np.sqrt(np.mean(window ** 2, axis=0))
    mav = np.mean(np.abs(window), axis=0)
    wl = np.sum(np.abs(np.diff(window, axis=0)), axis=0)
    # Zero crossings, ignoring tiny wiggles around zero (threshold = 5 % of RMS).
    threshold = 0.05 * rms
    crossed = (window[:-1] * window[1:] < 0) & (np.abs(window[:-1] - window[1:]) > threshold)
    zc = np.sum(crossed, axis=0)
    # Power spectrum of the window; segment length ~128 ms rounded to a power of two.
    nperseg = min(len(window), int(2 ** np.round(np.log2(max(0.128 * fs, 8)))))
    freqs, power = welch(window, fs=fs, nperseg=nperseg, axis=0)
    total = power.sum(axis=0)
    freq_col = freqs[:, None]
    with np.errstate(invalid="ignore", divide="ignore"):
        mnf = (freq_col * power).sum(axis=0) / total
        half = np.cumsum(power, axis=0) >= total / 2.0
        mdf = np.where(total > 0, freqs[np.argmax(half, axis=0)], np.nan)
    return {"rms_mv": rms, "mav_mv": mav, "wl": wl,
            "zc": zc.astype(float), "mnf_hz": mnf, "mdf_hz": mdf}


def extract_features(emg_path: Path, settings: FeatureSettings = FeatureSettings()
                     ) -> dict:
    """Slide a window over every channel of a raw EMG CSV and compute features.

    Returns ``{"channels", "t_center", "fs", "series", "duration_s"}`` where
    ``series[name]`` is a 2-D array shaped (n_windows, n_channels) and
    ``channels`` is the CSV column order.  Amplitude features are in millivolts.
    """
    times, columns, fs = load_raw_emg_csv(emg_path, limit_seconds=None)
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
            "series": series, "duration_s": float(times[-1] - times[0])}


def _windows(duration_s: float, settings: FeatureSettings
             ) -> tuple[tuple[float, float], tuple[float, float]]:
    """Resolve the start/end comparison windows, defaulting to first/last third."""
    if settings.start_s and settings.end_s:
        return settings.start_s, settings.end_s
    third = duration_s / 3.0
    return (0.0, third), (duration_s - third, duration_s)


def fatigue_trends(features: dict, settings: FeatureSettings = FeatureSettings()) -> list[dict]:
    """Per channel: how each feature changes from the start to the end of the ride.

    For every channel returns the start/end mean of each feature, the signed
    change and percent change, the linear slope of the two spectral features
    over the whole ride (Hz per minute; negative = fatigue), and a Mann-Whitney
    p-value comparing the start and end windows of the median frequency.
    """
    t = features["t_center"]
    (start_lo, start_hi), (end_lo, end_hi) = _windows(features["duration_s"], settings)
    start_mask = (t >= start_lo) & (t <= start_hi)
    end_mask = (t >= end_lo) & (t <= end_hi)
    rows = []
    for index, channel in enumerate(features["channels"]):
        row: dict = {"channel": channel}
        for name in FEATURE_NAMES:
            column = features["series"][name][:, index]
            start_vals = column[start_mask]
            end_vals = column[end_mask]
            start_mean = float(np.nanmean(start_vals)) if start_vals.size else None
            end_mean = float(np.nanmean(end_vals)) if end_vals.size else None
            change = (end_mean - start_mean) if start_mean is not None and end_mean is not None else None
            percent = (100.0 * change / start_mean) if change is not None and start_mean not in (None, 0) else None
            row[name] = {"start": start_mean, "end": end_mean,
                         "change": change, "percent": percent}
        # Fatigue slope and significance on the spectral features.
        for name in SPECTRAL_FEATURES:
            column = features["series"][name][:, index]
            good = np.isfinite(column)
            if good.sum() >= 10 and np.ptp(t[good]) > 0:
                fit = linregress(t[good], column[good])
                row[name]["slope_hz_per_min"] = float(fit.slope * 60.0)
            else:
                row[name]["slope_hz_per_min"] = None
            start_vals = column[start_mask & good]
            end_vals = column[end_mask & good]
            if start_vals.size >= 5 and end_vals.size >= 5:
                try:
                    row[name]["p_value"] = float(mannwhitneyu(start_vals, end_vals).pvalue)
                except ValueError:
                    row[name]["p_value"] = None
            else:
                row[name]["p_value"] = None
        rows.append(row)
    return rows


def quality_report(emg_path: Path, settings: FeatureSettings = FeatureSettings()) -> list[dict]:
    """A quick per-channel health check of the raw EMG (no diagnosis).

    offset_mv        mean of the raw signal; far from 0 means a DC offset
    below_20hz_pct   share of power below 20 Hz: movement artefact / drift
    mains_pct        share of power within 2 Hz of the mains frequency
    burst_ratio      envelope 95th / 10th percentile after cleaning; high means
                     the muscle clearly switches on and off, near 1 is noise or
                     a poor contact
    flat             the channel hardly changes (dead sensor)
    """
    times, columns, fs = load_raw_emg_csv(emg_path, limit_seconds=None)
    channels = list(columns)
    raw = np.column_stack([columns[name] for name in channels]) * MV_PER_VOLT
    nperseg = int(min(len(raw), 2 ** np.round(np.log2(max(4 * fs, 8)))))
    freqs, power = welch(raw, fs=fs, nperseg=nperseg, axis=0)
    total = power.sum(axis=0)
    share = lambda lo, hi: 100.0 * power[(freqs >= lo) & (freqs < hi)].sum(axis=0) / np.where(total > 0, total, np.nan)
    cleaned = _clean(raw, fs, settings)
    low = butter(4, 6.0, btype="low", fs=fs, output="sos")
    envelope = sosfiltfilt(low, np.abs(cleaned), axis=0)
    p10 = np.quantile(envelope, 0.10, axis=0)
    p95 = np.quantile(envelope, 0.95, axis=0)
    mains = settings.notch_hz or 60.0
    rows = []
    for index, channel in enumerate(channels):
        offset_mv = float(raw[:, index].mean())
        below_20hz_pct = float(share(0.0, 20.0)[index])
        mains_pct = float(share(mains - 2.0, mains + 2.0)[index])
        burst_ratio = float(p95[index] / max(p10[index], 1e-12))
        flat = bool(raw[:, index].std() < 1e-9)
        # Rule-based flags, matching DataLake W02 check_quality.py thresholds.
        warnings = []
        if flat:
            warnings.append(("danger", "訊號不變動（感測器未接或損壞）"))
        if mains_pct > 20:
            warnings.append(("danger", f"市電干擾過強（{mains_pct:.0f}% 功率在 {mains:.0f} Hz）"))
        if below_20hz_pct > 30:
            warnings.append(("warning", f"低頻偏多（{below_20hz_pct:.0f}% 功率 <20 Hz）：可能是動作偽影或電極鬆動"))
        if burst_ratio < 5:
            warnings.append(("warning", f"收放對比低（burst ratio {burst_ratio:.1f}）：肌肉切換不明顯或接觸不良"))
        rows.append({
            "channel": channel,
            "offset_mv": offset_mv,
            "below_20hz_pct": below_20hz_pct,
            "mains_pct": mains_pct,
            "burst_ratio": burst_ratio,
            "flat": flat,
            "warnings": warnings,
        })
    return rows


# Known EMG sampling rates seen in exports; used to flag a mislabelled file.
COMMON_EMG_RATES = (1000.0, 1024.0, 1111.111, 1259.259, 1500.0, 1925.926,
                    2000.0, 2048.0, 2148.148, 2222.222, 4000.0)


def mains_rate_check(emg_path: Path, mains_hz: float = 60.0) -> dict:
    """Use mains hum as a free frequency standard to test the sampling rate.

    Almost every recording picks up a little interference from the power grid,
    whose frequency is known precisely (60 Hz in Taiwan).  If the hum shows up
    at, say, 57.8 Hz, the signal is fine but the sampling rate written in the
    file is wrong by the same factor -- exactly the drift that corrupts a crank
    angle analysis.  Returns ``{peak_hz, n_channels, fs_file, implied_fs,
    nearest_common, ok}``; ``peak_hz`` is None when too few channels show a
    clear hum peak.
    """
    _times, columns, fs = load_raw_emg_csv(emg_path, limit_seconds=None)
    raw = np.column_stack([columns[name] for name in columns])
    nperseg = int(min(len(raw), 2 ** 17))
    freqs, power = welch(raw, fs=fs, nperseg=nperseg, axis=0)
    band = (freqs > mains_hz - 8.0) & (freqs < mains_hz + 8.0)
    if not band.any():
        return {"peak_hz": None, "n_channels": 0, "fs_file": float(fs),
                "implied_fs": None, "nearest_common": None, "ok": True}
    peak = freqs[band][np.argmax(power[band], axis=0)]
    clear = power[band].max(axis=0) / np.median(power[band], axis=0) > 4.0
    peaks = peak[clear]
    result = {"peak_hz": None, "n_channels": 0, "fs_file": float(fs),
              "implied_fs": None, "nearest_common": None, "ok": True}
    if len(peaks) >= 3:
        centre = float(np.median(peaks))
        agree = peaks[np.abs(peaks - centre) < 0.3]
        if len(agree) >= 3:
            found = float(np.median(agree))
            implied = fs * mains_hz / found
            nearest = min(COMMON_EMG_RATES, key=lambda f: abs(f - implied))
            result.update(peak_hz=found, n_channels=int(len(agree)),
                          implied_fs=float(implied),
                          nearest_common=(float(nearest) if abs(nearest - implied) / implied < 0.005 else None),
                          ok=bool(abs(found - mains_hz) < 0.5))
    return result
