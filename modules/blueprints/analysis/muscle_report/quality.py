"""EMG signal quality and burst position in the pedal turn, from the teacher's datastore."""
import numpy as np
from scipy import signal

MAINS_HZ = 60.0            # Taiwan
WINDOW_S = 0.250
STEP_S = 0.050


def bandpass(data, fs, lo=20.0, hi=450.0):
    hi = min(hi, 0.45 * fs)
    sos = signal.butter(4, [lo, hi], btype="band", fs=fs, output="sos")
    return signal.sosfiltfilt(sos, data, axis=0)


def rms_track(data, fs):
    """data [n, ch] in mV -> t (window centres), rms [windows, ch] of the 20-450 Hz band."""
    W = max(8, int(round(WINDOW_S * fs)))
    step = max(1, int(round(STEP_S * fs)))
    x = bandpass(data.astype(np.float64), fs)
    n = x.shape[0]
    if n < W:
        raise ValueError("The EMG recording is shorter than one analysis window.")
    starts = np.arange(0, n - W + 1, step)
    c2 = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(x * x, axis=0)])
    rms = np.sqrt((c2[starts + W] - c2[starts]) / W)
    return (starts + W / 2) / fs, rms.astype(np.float32)


def emg_quality(data, fs, rms):
    """Per channel: noise floor, signal-to-noise, mains share, clipping, flat line."""
    f, P = signal.welch(data.astype(np.float64), fs=fs, nperseg=int(min(len(data), 2 * fs)), axis=0)
    m = MAINS_HZ
    mains = P[(f > m - 2) & (f < m + 2)].sum(axis=0)
    total = P[(f > 10) & (f < min(500, fs / 2))].sum(axis=0) + 1e-30
    out = []
    for ch in range(data.shape[1]):
        r = rms[:, ch]
        p10, p95 = np.percentile(r, [10, 95])
        peak = float(np.max(np.abs(data[:, ch])))
        clip = float(np.mean(np.abs(data[:, ch]) >= 0.999 * peak)) if peak > 0 else 0.0
        flags = []
        if np.std(data[:, ch]) < 1e-6:
            flags.append("flat line")
        if mains[ch] / total[ch] > 0.3:
            flags.append("strong mains hum")
        if clip > 0.001:
            flags.append("clipping")
        snr = float(20 * np.log10((p95 + 1e-12) / (p10 + 1e-12)))
        if snr < 6 and "flat line" not in flags:
            flags.append("low contrast")
        out.append({"noise_mv": round(float(p10), 5), "snr_db": round(snr, 1),
                    "mains_share": round(float(mains[ch] / total[ch]), 3),
                    "offset_mv": round(float(np.mean(data[:, ch])), 5),
                    "peak_mv": round(peak, 4), "flags": flags})
    return out


def bursts_by_angle(t_feat, rms, names, t_angle, right_deg):
    """Where in the turn each muscle is most active, with the crank of its own leg as the
    reference (names ending in _L / ' L' / starting with L use the left crank).
    -> list of dict(name, crank, centre_deg, sharpness 0..1)"""
    out = []
    lo, hi = max(t_feat[0], t_angle[0]) + 3, min(t_feat[-1], t_angle[-1]) - 1
    m = (t_feat > lo) & (t_feat < hi)
    if m.sum() < 200:
        return out
    right = np.interp(t_feat[m], t_angle, right_deg)
    for c, name in enumerate(names):
        low = name.lower().replace(" ", "_")
        left = low.endswith("_l") or low.startswith("l_") or "left" in low
        w = np.clip(rms[m, c] - np.percentile(rms[m, c], 10), 0, None)
        if w.sum() <= 0:
            continue
        z = (w * np.exp(1j * np.radians(right + 180 * left))).sum() / w.sum()
        out.append({"name": name, "crank": "left" if left else "right",
                    "centre_deg": round(float(np.degrees(np.angle(z)) % 360), 1), "sharpness": round(float(abs(z)), 2)})
    return out
