"""Continuous pedal + EMG analysis, following the teacher's DataLake method.

DataLake (sync.py / emg.py / webapp plots.py) treats a ride as continuous
streams that must first be put on one clock:

1. EMG features: band-pass 20-450 Hz + 60 Hz notch, then RMS in 200 ms
   windows every 50 ms (``extract_features``), in mV.
2. Every stream becomes a cadence-versus-time curve: EMG from the RMS of the
   four channels with the clearest bursts (Hilbert phase speed), the power
   meter from its crank events, the video from its pedal cycles.
3. Mean cadence of each stream -> is the EMG time axis stretched (wrong
   sampling rate)?  Sliding the curves -> the shift between clocks, with the
   correlation r and the runner-up r as a trust check; three pairwise shifts
   give a closure error.
4. Every muscle's RMS is then shown on the same clock as cadence and power.

Alignment: the recorders' SYSTEM TIME first.  Every EMG sample carries the
PC wall clock (clock_epoch_s) and the pedal CSV carries the same wall clock
(timestamp), so pedal and EMG are overlaid directly on that clock.  Only when
system time is missing: the rhythm fit, then the DataLake cadence match.  The
DataLake check is always reported beside it (DataLake itself notes cadence
matching is only good to a few tenths of a second).

Surface EMG amplitude is ACTIVATION, not muscle force.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from scipy.signal import butter, hilbert, sosfiltfilt

from modules.blueprints.analysis.pedal.angle_emg import _emg, _filter, _events, _angles, _shared_clock
from modules.blueprints.analysis.pedal.cycle_emg import _resolve_clock
from modules.blueprints.analysis.pedal.csv_import import load_pedal_csv

MV_PER_VOLT = 1000.0
GRID_S = 0.05            # DataLake puts every cadence curve on a 20 Hz grid
COMMON_EMG_RATES = (1000.0, 1024.0, 1111.111, 1259.259, 1500.0, 1925.926, 2000.0, 2048.0,
                    2148.148, 2222.222, 4000.0)


@dataclass(frozen=True)
class ContinuousSettings:
    grid_hz: float = 10.0          # display resample rate
    window_s: float = 0.20         # DataLake FEATURE_WINDOW_S
    step_s: float = 0.05           # DataLake FEATURE_STEP_S
    max_gap_s: float = 0.5         # bridge no pedal data across gaps larger than this
    scale: float | None = None
    offset_s: float | None = None

    def validate(self) -> None:
        if not 2 <= self.grid_hz <= 60 or not 0 < self.step_s <= self.window_s <= 1.0:
            raise ValueError("連續分析的取樣率或 RMS 視窗設定不正確。")


# ---------------------------------------------------------------------------
# DataLake building blocks (sync.py / analysis.py / emg.py)
# ---------------------------------------------------------------------------
def _window_rms(filtered: np.ndarray, t: np.ndarray, fs: float, window_s: float, step_s: float):
    """RMS (mV) of every channel in sliding windows; the window mean is removed
    first, as in DataLake ``window_features``.  Returns (t_center, rms)."""
    n_win = max(2, int(round(window_s * fs)))
    n_step = max(1, int(round(step_s * fs)))
    starts = np.arange(0, filtered.shape[0] - n_win + 1, n_step)
    if not len(starts):
        return np.array([]), np.empty((0, filtered.shape[1]))
    zero = np.zeros((1, filtered.shape[1]))
    s1 = np.vstack([zero, np.cumsum(filtered, axis=0)])
    s2 = np.vstack([zero, np.cumsum(filtered ** 2, axis=0)])
    mean = (s1[starts + n_win] - s1[starts]) / n_win
    power = (s2[starts + n_win] - s2[starts]) / n_win - mean ** 2
    t_center = t[starts] + (n_win - 1) / (2.0 * fs)
    return t_center, np.sqrt(np.maximum(power, 0.0)) * MV_PER_VOLT


def _dominant_rate(x: np.ndarray, fs: float, lo: float = 30.0, hi: float = 150.0) -> float:
    """Main repetition rate (per minute) from the largest spectral peak."""
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 16:
        return float("nan")
    x = x - x.mean()
    n = int(2 ** np.ceil(np.log2(len(x) * 8)))
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)), n))
    freq = np.fft.rfftfreq(n, d=1.0 / fs) * 60.0
    band = (freq >= lo) & (freq <= hi)
    return float(freq[band][np.argmax(spec[band])])


def _instantaneous_rate(t: np.ndarray, x: np.ndarray, fs: float) -> np.ndarray:
    """Cadence at every instant: band-pass around the main rate, Hilbert phase
    speed, then smoothed over about two cycles."""
    x = np.asarray(x, float)
    x = np.where(np.isfinite(x), x, np.nanmean(x)) - np.nanmean(x)
    f0 = _dominant_rate(x, fs) / 60.0
    if not np.isfinite(f0) or f0 <= 0:
        return np.full(len(t), np.nan)
    sos = butter(2, [0.6 * f0, min(1.5 * f0, 0.45 * fs)], btype="bandpass", fs=fs, output="sos")
    phase = np.unwrap(np.angle(hilbert(sosfiltfilt(sos, x))))
    rate = np.gradient(phase, t) / (2 * np.pi) * 60.0
    smooth = butter(2, 0.5 * f0, btype="lowpass", fs=fs, output="sos")
    return sosfiltfilt(smooth, rate)


def _emg_cadence(t: np.ndarray, rms: np.ndarray, n_best: int = 4):
    """Cadence from EMG: median over the channels with the clearest bursts
    (95th / 10th percentile of RMS).  Returns (t, cadence, channel indexes)."""
    if len(t) < 64:
        return t, np.full(len(t), np.nan), []
    fs = 1.0 / float(np.median(np.diff(t)))
    contrast = [np.nanpercentile(rms[:, i], 95) / max(np.nanpercentile(rms[:, i], 10), 1e-12)
                for i in range(rms.shape[1])]
    best = list(np.argsort(contrast)[::-1][:n_best])
    curves = np.column_stack([_instantaneous_rate(t, rms[:, i], fs) for i in best])
    return t, np.nanmedian(curves, axis=1), best


def _event_cadence(events: np.ndarray):
    """Cadence from successive revolution times (crank events or video cycles)."""
    events = np.asarray(events, float)
    if len(events) < 3:
        return np.array([]), np.array([])
    mid, cad = (events[1:] + events[:-1]) / 2.0, 60.0 / np.diff(events)
    ok = (cad > 20) & (cad < 200)
    return mid[ok], cad[ok]


def _steady_mean(t: np.ndarray, cadence: np.ndarray, trim_s: float = 15.0) -> float:
    """Mean cadence, ignoring the start and end where the rider speeds up or stops."""
    ok = np.isfinite(cadence)
    if not ok.any():
        return float("nan")
    t, cadence = t[ok], cadence[ok]
    mid = (t > t.min() + trim_s) & (t < t.max() - trim_s)
    return float(np.mean(cadence[mid] if mid.sum() > 10 else cadence))


def _best_offset(ref_t, ref, other_t, other, max_lag_s: float = 30.0, trim_s: float = 10.0) -> dict:
    """Shift to ADD to ``other``'s times to line it up with ``ref``.  r is the
    correlation at the best shift, runner_up_r the best one at least 2 s away."""
    ok_a, ok_b = np.isfinite(ref), np.isfinite(other)
    ta, a, tb, b = ref_t[ok_a], ref[ok_a], other_t[ok_b], other[ok_b]
    empty = {"shift_s": None, "r": None, "runner_up_r": None, "overlap_s": 0.0}
    if len(ta) < 10 or len(tb) < 10:
        return empty
    lags = np.arange(-max_lag_s, max_lag_s + GRID_S, GRID_S)
    r = np.full(len(lags), np.nan)
    overlap = np.zeros(len(lags))
    for i, lag in enumerate(lags):
        lo = max(ta[0], tb[0] + lag) + trim_s
        hi = min(ta[-1], tb[-1] + lag) - trim_s
        if hi - lo < 30.0:                         # DataLake needs 30 s in common
            continue
        g = np.arange(lo, hi, GRID_S)
        x = np.interp(g, ta, a)
        y = np.interp(g, tb + lag, b)
        x, y = x - x.mean(), y - y.mean()
        denom = np.sqrt(np.sum(x * x) * np.sum(y * y))
        r[i] = np.sum(x * y) / denom if denom > 0 else np.nan
        overlap[i] = hi - lo
    if np.all(np.isnan(r)):
        return empty
    i = int(np.nanargmax(r))
    far = np.abs(lags - lags[i]) > 2.0
    runner = float(np.nanmax(r[far])) if np.any(np.isfinite(r[far])) else None
    return {"shift_s": float(lags[i]), "r": float(r[i]), "runner_up_r": runner, "overlap_s": float(overlap[i])}


def _trusted(offset: dict) -> bool:
    """DataLake: a best shift whose runner-up is nearly as good is not trustworthy."""
    if offset.get("r") is None:
        return False
    runner = offset.get("runner_up_r")
    return offset["r"] >= 0.5 and (runner is None or offset["r"] - runner >= 0.1)


def _combine(pe, ve, vp) -> dict:
    """Least-squares compromise of the three pairwise shifts plus the closure error."""
    if None not in (pe, ve, vp):
        return {"pedal_shift_s": (2 * pe + ve - vp) / 3.0, "video_shift_s": (pe + 2 * ve + vp) / 3.0,
                "closure_s": ve - (vp + pe)}
    return {"pedal_shift_s": pe, "video_shift_s": ve, "closure_s": None}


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
        index = np.searchsorted(pt[ok], grid_s).clip(1, ok.sum() - 1)
        series[(pt[ok][index] - pt[ok][index - 1]) > max_gap_s] = np.nan
        out[field] = series
    return out


def _thin(t, values, window, step_s=0.25):
    """Downsample a curve for display, inside the pedalling window (the
    Hilbert curve swings wildly before the rider starts and after they stop)."""
    t, values = np.asarray(t, float), np.asarray(values, float)
    keep = (t >= window[0]) & (t <= window[1])
    t, values = t[keep], values[keep]
    if len(t) < 2:
        return {"t": [], "cadence_rpm": []}
    grid = np.arange(t[0], t[-1], step_s)
    out = np.interp(grid, t, values)
    return {"t": np.round(grid, 2).tolist(),
            "cadence_rpm": [None if not np.isfinite(v) else round(float(v), 2) for v in out]}


# ---------------------------------------------------------------------------
# Whole analysis
# ---------------------------------------------------------------------------
def analyze_continuous_emg(emg_path, pedal_path, sides, settings: ContinuousSettings = ContinuousSettings(),
                           video_cycles=None) -> dict:
    """Shared time grid (pedal-session seconds) with every muscle's RMS (mV),
    cadence / power / balance, and the DataLake synchronisation check.

    ``video_cycles``: optional [[start, end], ...] pedal cycles from the video
    analysis (any clock); adds the video stream to the check.
    """
    settings.validate()
    t, raw, names, fs, emg_clock = _emg(emg_path)
    angle, _calibrated = _angles(pedal_path)
    filtered, envelope = _filter(raw, fs)
    events = np.asarray(_events(angle), float)
    if len(events) < 6:
        raise ValueError("有效踏板圈數不足。")

    # --- 1. EMG features on the EMG file clock -----------------------------------
    t_rms, rms = _window_rms(filtered, t, fs, settings.window_s, settings.step_s)
    if len(t_rms) < 64:
        raise ValueError("EMG 太短，無法做連續分析。")
    rate_t = np.arange(t_rms[0], t_rms[-1], GRID_S)
    rms_grid = np.column_stack([np.interp(rate_t, t_rms, rms[:, i]) for i in range(rms.shape[1])])
    _, emg_cad_file, best = _emg_cadence(rate_t, rms_grid)
    ped_t, ped_cad = _event_cadence(events)
    vid_t, vid_cad = _event_cadence(np.r_[[c[0] for c in video_cycles], video_cycles[-1][1]]) \
        if video_cycles else (np.array([]), np.array([]))

    # --- 2. Is the EMG time axis stretched? (mean cadence, file clock) ------------
    means = {"emg": _steady_mean(rate_t, emg_cad_file), "pedal": _steady_mean(ped_t, ped_cad),
             "video": _steady_mean(vid_t, vid_cad) if len(vid_t) else None}
    others = [v for k, v in means.items() if k != "emg" and v is not None and np.isfinite(v)]
    timebase = {"fs_file": float(fs)}
    if others and np.isfinite(means["emg"]) and means["emg"] > 0:
        ratio = float(np.mean(others)) / means["emg"]          # > 1: EMG file clock runs slow
        implied = float(fs) * ratio
        nearest = min(COMMON_EMG_RATES, key=lambda f: abs(f - implied))
        timebase.update({"ratio": ratio, "fs_implied": implied, "ok": bool(abs(ratio - 1.0) < 0.01),
                         "fs_nearest_common": nearest if abs(nearest - implied) / implied < 0.005 else None,
                         "others_agree": bool(len(others) == 2 and abs(others[0] - others[1]) / np.mean(others) < 0.01)})

    # --- 3. Put EMG on the pedal-session clock ------------------------------------
    shared = None if settings.scale is not None else _shared_clock(emg_clock, t, pedal_path)
    try:
        if shared is not None:
            session_t = t / shared["scale"] + shared["offset_s"]
            clock = {"state": "系統時間對齊", "scale": float(shared["scale"]),
                     "residual_std_s": shared["residual_std_s"], "source": "system_time"}
        else:
            session_t, clock = _resolve_clock(t, envelope, events, fs, emg_clock, pedal_path, settings)
            clock = {**clock, "source": "clock"}
    except ValueError:
        # DataLake fallback: correct the time base from the cadence ratio, then
        # slide the EMG cadence curve onto the pedal one.
        ratio = timebase.get("ratio")
        if not ratio:
            raise ValueError("無法對齊 EMG 與踏板時間：共用時鐘與 DataLake 踏頻比對都失敗。")
        shift = _best_offset(ped_t, ped_cad, rate_t / ratio, emg_cad_file)
        if not _trusted(shift):
            raise ValueError("無法可靠對齊 EMG 與踏板時間：DataLake 踏頻比對的最佳位移不夠明確。")
        session_t = t / ratio + shift["shift_s"]
        clock = {"state": "DataLake 踏頻比對", "scale": 1.0 / ratio, "source": "datalake"}
    emg_cad_t = np.interp(rate_t, t, session_t)
    # Revolutions per session second = per file second x (file s / session s).
    emg_cad = emg_cad_file * (rate_t[-1] - rate_t[0]) / (emg_cad_t[-1] - emg_cad_t[0])

    # --- 4. DataLake shifts on the shared clock (residual check) -----------------
    pe = _best_offset(emg_cad_t, emg_cad, ped_t, ped_cad)
    ve =_best_offset(emg_cad_t, emg_cad, vid_t, vid_cad, max_lag_s=max(30.0, float(events[-1]))) \
        if len(vid_t) else {"shift_s": None}
    vp = _best_offset(ped_t, ped_cad, vid_t, vid_cad, max_lag_s=max(30.0, float(events[-1]))) \
        if len(vid_t) else {"shift_s": None}
    combined = _combine(pe.get("shift_s"), ve.get("shift_s"), vp.get("shift_s"))

    # --- 5. Display grid: overlap of EMG and pedalling ---------------------------
    lo = max(float(session_t.min()), float(events.min()))
    hi = min(float(session_t.max()), float(events.max()))
    if hi - lo < 2.0:
        raise ValueError("EMG 與踏板資料重疊時間太短。")
    grid = np.arange(lo, hi, 1.0 / settings.grid_hz)
    rms_session = np.interp(t_rms, t, session_t)
    channels, rms_series = [], {}
    for index, name in enumerate(names):
        on_grid = np.interp(grid, rms_session, rms[:, index], left=np.nan, right=np.nan)
        channels.append({"channel": name, "side": sides.get(name),
                         "ref_mv": float(np.nanpercentile(on_grid, 99)) if np.isfinite(on_grid).any() else 0.0,
                         "mean_mv": float(np.nanmean(on_grid)) if np.isfinite(on_grid).any() else 0.0,
                         "cadence_source": index in best})
        rms_series[name] = on_grid
    pedal = _pedal_series(pedal_path, grid, settings.max_gap_s)
    if len(ped_t):
        pedal["cadence_event_rpm"] = np.interp(grid, ped_t, ped_cad, left=np.nan, right=np.nan)

    video_shift = ve.get("shift_s")
    curves = {"emg": _thin(emg_cad_t, emg_cad, (lo, hi)), "pedal": _thin(ped_t, ped_cad, (lo, hi))}
    if len(vid_t) and video_shift is not None:
        curves["video"] = _thin(vid_t + video_shift, vid_cad, (lo, hi))
    datalake = {"mean_cadence": means, "timebase": timebase, "pedal_to_emg": pe,
                "video_to_emg": ve if len(vid_t) else None, "video_to_pedal": vp if len(vid_t) else None,
                "combined": combined, "pedal_trusted": _trusted(pe), "curves": curves,
                "emg_cadence_channels": [names[i] for i in best]}
    return {"grid_s": grid, "rms_series": rms_series, "channels": channels,
            "pedal": pedal, "sync": clock, "datalake": datalake, "window": (lo, hi),
            "settings": {"grid_hz": settings.grid_hz, "window_s": settings.window_s, "step_s": settings.step_s}}
