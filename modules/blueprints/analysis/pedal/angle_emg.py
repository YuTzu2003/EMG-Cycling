from __future__ import annotations
import re
from pathlib import Path
import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt, find_peaks, iirnotch, sosfiltfilt

MUSCLES = {"BF": "股二頭肌", "VM": "股內側肌", "RF": "股直肌", "VL": "股外側肌","TA": "脛前肌", "GAS": "腓腸肌", "SOL": "比目魚肌"}
MUSCLE_KEYS = {"BF": "biceps", "VM": "vastus medialis", "RF": "rectus", "VL": "vastus lateralis","TA": "tibialis", "GAS": "gastroc", "SOL": "soleus"}


def _muscle_key(name: str) -> str | None:
    """Classify both human CSV headers and slot-prefixed collection headers.

    The collector writes names such as ``Vastus_medialis_R`` while imported
    historical files may use ``S03_R_Vastus medialis``.  Separators must not
    change the anatomical classification.
    """
    normalized = re.sub(r"[_-]+", " ", name.casefold())
    return next((key for key, token in MUSCLE_KEYS.items() if token in normalized), None)


def _emg(path: Path):
    frame = pd.read_csv(path, encoding="utf-8-sig")
    if "time_seconds" not in frame or len(frame) < 2000:
        raise ValueError("EMG CSV 缺少 time_seconds 或資料不足。")
    meta = {"time_seconds", "clock_epoch_s"}
    names = [name for name in frame if name not in meta and pd.api.types.is_numeric_dtype(frame[name])]
    if not names:
        raise ValueError("EMG CSV 沒有數值通道。")
    t = frame.time_seconds.to_numpy(dtype=float)
    dt = np.diff(t)
    if not np.all(np.isfinite(t)) or np.any(dt <= 0):
        raise ValueError("EMG 時間欄位必須遞增。")
    fs = 1 / np.median(dt)
    if fs <= 1000:
        raise ValueError("EMG 取樣率不足，無法使用 20–450 Hz 濾波。")
    values = frame[names].to_numpy(dtype=float)
    if not np.all(np.isfinite(values)):
        raise ValueError("EMG 通道含缺漏或非數值資料。")
    # clock_epoch_s (if the collector wrote it) carries wall-clock time per sample
    # for the shared-software-clock fallback; None when absent (older files).
    clock = frame["clock_epoch_s"].to_numpy(dtype=float) if "clock_epoch_s" in frame else None
    return t, values, names, fs, clock


def _angles(path: Path, crank_event_angle_deg: float = 0.0):
    frame = pd.read_csv(path, encoding="utf-8-sig")
    calibrated = {"t_session_s", "right_pedal_deg", "left_pedal_deg", "crank_revolutions", "pedaling"}
    if calibrated <= set(frame):
        angle = frame[list(calibrated)].apply(pd.to_numeric, errors="coerce").dropna().sort_values("t_session_s")
        if len(angle) < 6 or np.any(np.diff(angle.t_session_s.to_numpy(float)) <= 0):
            raise ValueError("校正角度檔資料不足或時間順序不正確。")
        return angle, True
    required = {"session_seconds", "crank_revolutions", "crank_event_time"}
    if not required <= set(frame):
        raise ValueError("請選取本專案 Pedal CSV，或含踏板角度欄位的校正 CSV。")
    frame = frame.sort_values("session_seconds").dropna(subset=["session_seconds", "crank_revolutions"])
    # One row per revolution counter. The BLE event clock is 1/1024 s,
    # wrapping at 65536; packet arrival time gives the session-time anchor.
    changed = frame.crank_revolutions.diff().fillna(0).between(1, 3)
    events = frame.loc[changed, ["session_seconds", "crank_revolutions", "crank_event_time"]].copy()
    if len(events) < 6:
        raise ValueError("踏板曲柄事件不足，無法建立有效踩踏圈。")
    event_t = events.session_seconds.to_numpy(dtype=float)
    clock = events.crank_event_time.to_numpy(dtype=float)
    if np.all(np.isfinite(clock)):
        gaps = (np.diff(clock) % 65536) / 1024
        plausible = (gaps > 0.25) & (gaps < 3)
        # Use event-clock intervals, anchored at first packet. Avoid BLE
        # notification jitter, but reject counter skips / implausible gaps.
        if plausible.mean() >= 0.8:
            event_t = event_t[0] + np.r_[0, np.cumsum(np.where(plausible, gaps, np.diff(event_t)))]
    rev = events.crank_revolutions.to_numpy(dtype=float)
    keep = np.r_[True, (np.diff(event_t) > 0.25) & (np.diff(event_t) < 3) & (np.diff(rev) == 1)]
    event_t, rev = event_t[keep], rev[keep]
    if len(event_t) < 6:
        raise ValueError("有效且連續的曲柄事件不足。")
    # Dense phase samples, one per 0.01 s, only inside uninterrupted cycles.
    times, revolutions = [], []
    for index in range(len(event_t) - 1):
        duration = event_t[index + 1] - event_t[index]
        if rev[index + 1] != rev[index] + 1 or not 0.3 <= duration <= 3:
            continue
        segment = np.arange(event_t[index], event_t[index + 1], .01)
        times.append(segment)
        revolutions.append(rev[index] + (segment - event_t[index]) / duration)
    if not times:
        raise ValueError("踏板沒有完整的連續踩踏圈。")
    t = np.concatenate(times)
    r = np.concatenate(revolutions)
    # Shift the relative crank-event phase (0 deg = counter tick) to true pedal
    # angle using the measured crank-event angle. Event timing is untouched
    # (it comes from crank_revolutions, not this angle), so EMG sync is unaffected.
    phase = ((r % 1) * 360 + crank_event_angle_deg) % 360
    return pd.DataFrame({"t_session_s": t, "right_pedal_deg": phase,
                         "left_pedal_deg": (phase + 180) % 360,
                         "crank_revolutions": r, "pedaling": 1}), False


def _filter(values, fs):
    band = butter(4, [20, 450], fs=fs, btype="band", output="sos")
    notch_b, notch_a = iirnotch(60, 30, fs)
    low = butter(4, 6, fs=fs, btype="low", output="sos")
    filtered = np.column_stack([filtfilt(notch_b, notch_a, sosfiltfilt(band, values[:, i]))
                                for i in range(values.shape[1])])
    envelope = np.column_stack([sosfiltfilt(low, np.abs(filtered[:, i]))
                                for i in range(values.shape[1])])
    return filtered, envelope


def _events(angle):
    t = angle.t_session_s.to_numpy(float)
    rev = angle.crank_revolutions.to_numpy(float)
    valid = np.isfinite(rev) & (angle.pedaling.to_numpy(float) > 0)
    t, rev = t[valid], rev[valid]
    events = []
    # Match the Qt implementation: reconstruct every whole revolution that
    # falls between two valid BLE observations, including counter skips.
    # Packet loss is common in a pedal stream and must not remove otherwise
    # usable timing references for EMG clock synchronisation.
    for target in range(int(np.ceil(rev.min())), int(np.floor(rev.max())) + 1):
        at = np.searchsorted(rev, target)
        if 0 < at < len(rev) and rev[at] > rev[at - 1]:
            events.append(np.interp(target, rev[at - 1:at + 1], t[at - 1:at + 1]))
    return np.asarray(events)


# Per-cycle alignment jitter tolerated when auto-fitting the EMG<->pedal clock.
# Relaxed from the original 0.15 s: captures with clean pedalling rhythm
# (correlation > 0.9) were being rejected for exceeding 0.15 s by ~0.01 s even
# though their fitted scale was sound, while a near-identical capture that happened
# to land just under 0.15 s passed. 0.20 s keeps genuinely drifting fits out.
_CLOCK_RESIDUAL_TOLERANCE_S = .20

# Skip this many seconds of the start-up ramp before fitting the EMG<->pedal
# clock. A standing start accelerating up to cadence has rapidly changing
# cadence in the first cycles, which breaks the constant-ratio assumption and
# inflates the residual even when the rest of the ride is steady. Trimming the
# warm-up is only applied when enough cycles remain afterwards.
_CLOCK_WARMUP_SKIP_S = 5.0


def _fit_clock(t, envelope, event_t, fs):
    # Drop the warm-up ramp from both pedal events and EMG bursts before fitting.
    burst_floor = -np.inf
    if len(event_t):
        cut = event_t[0] + _CLOCK_WARMUP_SKIP_S
        trimmed = event_t[event_t >= cut]
        if len(trimmed) >= 12:
            event_t, burst_floor = trimmed, cut
    period = float(np.median(np.diff(event_t)))
    candidates = []
    for index in range(envelope.shape[1]):
        trace = envelope[:, index]
        if np.std(trace) <= 0:
            continue
        peaks, _ = find_peaks(trace / np.std(trace), distance=max(1, int(.6 * period * fs)), prominence=.8)
        bursts = t[peaks]
        bursts = bursts[bursts >= burst_floor]
        if len(bursts) < 12 or abs(len(bursts) - len(event_t)) > .25 * len(event_t):
            continue
        best = None
        for shift in range(-25, 26):
            bt = bursts[max(0, -shift):]
            et = event_t[max(0, shift):]
            count = min(len(bt), len(et))
            if count < 10:
                continue
            corr = np.corrcoef(np.diff(bt[:count]), np.diff(et[:count]))[0, 1]
            if np.isfinite(corr) and (best is None or corr > best[0]):
                best = (corr, bt[:count], et[:count])
        if best is None or best[0] < .4:
            continue
        corr, bt, et = best
        scale, intercept = np.polyfit(et, bt, 1)
        residual = bt - (scale * et + intercept)
        if .8 <= scale <= 1.2 and np.std(residual) < _CLOCK_RESIDUAL_TOLERANCE_S:
            candidates.append({"channel_index": index, "scale": float(scale),
                               "intercept": float(intercept),
                               "correlation": float(corr), "residual_std_s": float(np.std(residual)),
                               "matched": len(bt)})
    candidates.sort(key=lambda item: (-item["correlation"], item["residual_std_s"]))
    if not candidates:
        return None, []
    # Trust the single most rhythm-correlated channel (ties broken by lowest
    # residual) rather than a median across channels: when one channel tracks the
    # pedal tightly and the rest drift, a median washes the good estimate out.
    return candidates[0]["scale"], candidates[:4]


def _shared_clock(emg_clock, t, pedal_path):
    """Method 2 fallback: align EMG and pedal through a shared wall clock.

    The collector stamps every EMG sample with ``clock_epoch_s`` (time.time())
    and the pedal CSV records the same wall clock in ``timestamp`` alongside its
    relative ``session_seconds``.  Fitting pedal session time against its wall
    clock and composing it with the EMG wall clock yields both the clock ratio
    and the start offset directly — no rhythm correlation, no expected-angle
    template.  Returns ``{scale, offset_s, residual_std_s}`` consistent with
    ``session_t = t / scale + offset_s``, or ``None`` when unavailable.
    """
    if emg_clock is None or len(emg_clock) != len(t) or not np.all(np.isfinite(emg_clock)):
        return None
    try:
        frame = pd.read_csv(pedal_path, encoding="utf-8-sig")
    except (OSError, ValueError):
        return None
    if not {"timestamp", "session_seconds"} <= set(frame):
        return None
    pedal = frame[["timestamp", "session_seconds"]].apply(pd.to_numeric, errors="coerce").dropna()
    if len(pedal) < 6:
        return None
    wall = pedal.timestamp.to_numpy(float)
    session = pedal.session_seconds.to_numpy(float)
    if np.ptp(wall) <= 0:
        return None
    pedal_rate, pedal_zero = np.polyfit(wall, session, 1)
    if not 0.8 <= pedal_rate <= 1.2:
        return None
    # The two recordings must actually overlap in wall-clock time.
    if emg_clock.max() < wall.min() or emg_clock.min() > wall.max():
        return None
    predicted = pedal_rate * emg_clock + pedal_zero  # each EMG sample's pedal-session time
    slope, intercept = np.polyfit(t, predicted, 1)
    if not np.isfinite(slope) or slope <= 0:
        return None
    scale = 1.0 / slope
    if not 0.8 <= scale <= 1.2:
        return None
    residual = predicted - (slope * t + intercept)
    if not np.isfinite(residual).all() or np.std(residual) > 2.0:
        return None
    return {"scale": float(scale), "offset_s": float(intercept),
            "residual_std_s": float(np.std(residual))}


def _side_name(name: str, side: str | None) -> str:
    if side not in {"L", "R"}:
        return name
    if re.match(r"^(?:[LR]_)?S\d+(?:_[LR])?_", name, flags=re.IGNORECASE):
        return name
    return re.sub(r"_[RL]$", "", name, flags=re.IGNORECASE) + f"_{side}"


