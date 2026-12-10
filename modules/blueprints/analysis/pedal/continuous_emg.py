"""Continuous pedal + EMG analysis (NOT per-cycle, NOT angle-based).

Shows the whole continuous pedalling-exertion series: how each muscle's
activation amplitude evolves over the session alongside cadence, power and
left/right balance, on one shared time axis. Unlike the cycle tab (one row per
crank revolution) and the angle tab (binned by crank angle), this keeps the full
time course so you can see when each muscle fires and how its amplitude tracks
cadence and power over the ride.

Surface EMG amplitude is ACTIVATION, not muscle force: force cannot be inferred
from EMG alone without a subject-specific calibration.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from modules.blueprints.analysis.pedal.angle_emg import _emg, _filter, _events, _angles
from modules.blueprints.analysis.pedal.cycle_emg import _resolve_clock
from modules.blueprints.analysis.pedal.csv_import import load_pedal_csv

MV_PER_VOLT = 1000.0


@dataclass(frozen=True)
class ContinuousSettings:
    grid_hz: float = 10.0          # display resample rate
    rms_window_s: float = 0.20     # sliding-RMS window for the activation trace
    percentile: float = 99.0       # per-channel normalization reference
    max_gap_s: float = 0.5         # bridge no data across gaps larger than this
    scale: float | None = None
    offset_s: float | None = None

    def validate(self) -> None:
        if not 2 <= self.grid_hz <= 60 or not 0.05 <= self.rms_window_s <= 1.0:
            raise ValueError("連續分析的取樣率或 RMS 視窗設定不正確。")


def _sliding_rms(signal: np.ndarray, win: int) -> np.ndarray:
    win = max(1, win)
    power = np.convolve(signal ** 2, np.ones(win) / win, mode="same")
    return np.sqrt(np.maximum(power, 0.0))


def _pedal_series(pedal_path, grid_s, max_gap_s):
    """Resample pedal power / cadence / balance onto the display grid (NaN across gaps)."""
    try:
        records = load_pedal_csv(pedal_path)
    except (ValueError, OSError):
        return {}
    if not records:
        return {}
    pt = np.array([r["session_seconds"] for r in records], dtype=float)
    order = np.argsort(pt)
    pt = pt[order]
    out = {}
    for field in ("power_w", "cadence_rpm", "left_balance_percent", "left_power_w", "right_power_w"):
        values = np.array([(r.get(field) if r.get(field) is not None else np.nan) for r in records], float)[order]
        ok = np.isfinite(values)
        if ok.sum() < 2:
            continue
        series = np.interp(grid_s, pt[ok], values[ok], left=np.nan, right=np.nan)
        # Blank long gaps so the chart does not draw a straight line across them.
        gaps = pt[ok][np.searchsorted(pt[ok], grid_s).clip(1, ok.sum() - 1)] - \
               pt[ok][np.searchsorted(pt[ok], grid_s).clip(1, ok.sum() - 1) - 1]
        series[gaps > max_gap_s] = np.nan
        out[field] = series
    return out


def analyze_continuous_emg(emg_path, pedal_path, sides, settings: ContinuousSettings = ContinuousSettings()) -> dict:
    """Return a shared time grid with per-muscle activation amplitude (mV) plus
    cadence / power / balance, all aligned to pedal-session time."""
    settings.validate()
    t, raw, names, fs, emg_clock = _emg(emg_path)
    angle, _calibrated = _angles(pedal_path)
    filtered, envelope = _filter(raw, fs)
    events = _events(angle)
    if len(events) < 6:
        raise ValueError("有效踏板圈數不足。")
    session_t, sync = _resolve_clock(t, envelope, events, fs, emg_clock, pedal_path, settings)

    # Analysis window = overlap of EMG (in session time) and the pedalling span.
    lo = max(float(session_t.min()), float(events.min()))
    hi = min(float(session_t.max()), float(events.max()))
    if hi - lo < 2.0:
        raise ValueError("EMG 與踏板資料重疊時間太短。")
    grid = np.arange(lo, hi, 1.0 / settings.grid_hz)
    win = int(round(settings.rms_window_s * fs))

    channels = []
    rms_series = {}
    for index, name in enumerate(names):
        rms = _sliding_rms(filtered[:, index], win) * MV_PER_VOLT
        on_grid = np.interp(grid, session_t, rms, left=np.nan, right=np.nan)
        ref = float(np.nanpercentile(on_grid, settings.percentile)) if np.isfinite(on_grid).any() else 0.0
        side = sides.get(name)
        channels.append({"channel": name, "side": side, "ref_mv": ref})
        rms_series[name] = on_grid

    pedal = _pedal_series(pedal_path, grid, settings.max_gap_s)
    # Cadence from crank events (independent of BLE packet cadence).
    ev = np.asarray(events, float)
    ev_mid = (ev[:-1] + ev[1:]) / 2
    ev_cad = 60.0 / np.diff(ev)
    plausible = (ev_cad > 20) & (ev_cad < 200)
    if plausible.any():
        pedal["cadence_event_rpm"] = np.interp(grid, ev_mid[plausible], ev_cad[plausible],
                                               left=np.nan, right=np.nan)

    return {"grid_s": grid, "rms_series": rms_series, "channels": channels,
            "pedal": pedal, "sync": sync, "window": (lo, hi),
            "settings": {"grid_hz": settings.grid_hz, "rms_window_s": settings.rms_window_s}}
