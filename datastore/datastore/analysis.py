"""Signal processing: EMG features, quality checks, summaries, crank-angle profile."""
import numpy as np
from scipy import signal

import config


def bandpass(data, fs, lo=20.0, hi=450.0):
    hi = min(hi, 0.45 * fs)
    sos = signal.butter(4, [lo, hi], btype="band", fs=fs, output="sos")
    return signal.sosfiltfilt(sos, data, axis=0)


def emg_features(data, fs):
    """data [n, ch] in mV -> t (window centres), rms, mav, mdf, mnf  each [windows, ch]."""
    W = max(8, int(round(config.FEATURE_WINDOW_S * fs)))
    step = max(1, int(round(config.FEATURE_STEP_S * fs)))
    x = bandpass(data.astype(np.float64), fs)
    n = x.shape[0]
    if n < W:
        raise ValueError("The EMG recording is shorter than one analysis window.")
    starts = np.arange(0, n - W + 1, step)
    c2 = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(x * x, axis=0)])
    c1 = np.vstack([np.zeros((1, x.shape[1])), np.cumsum(np.abs(x), axis=0)])
    rms = np.sqrt((c2[starts + W] - c2[starts]) / W)
    mav = (c1[starts + W] - c1[starts]) / W
    mdf = np.empty_like(rms)
    mnf = np.empty_like(rms)
    for ch in range(x.shape[1]):
        f, _, S = signal.spectrogram(x[:, ch], fs=fs, nperseg=W, noverlap=W - step,
                                     window="hann", detrend=False, mode="psd")
        S = S[:, :len(starts)]
        tot = S.sum(axis=0) + 1e-30
        cum = np.cumsum(S, axis=0) / tot
        mdf[:S.shape[1], ch] = f[np.argmax(cum >= 0.5, axis=0)]
        mnf[:S.shape[1], ch] = (f[:, None] * S).sum(axis=0) / tot
        mdf[S.shape[1]:, ch] = np.nan
        mnf[S.shape[1]:, ch] = np.nan
    t = (starts + W / 2) / fs
    return t, rms.astype(np.float32), mav.astype(np.float32), mdf.astype(np.float32), mnf.astype(np.float32)


def check_sampling_rate(data, fs, mains=None):
    """Mains hum is a free frequency reference. If its peak is not where the mains
    frequency is, the time axis (sampling rate) is off by the same factor."""
    mains = mains or config.MAINS_HZ
    nper = int(min(len(data), 8 * fs))
    if nper < 2 * fs:
        return None
    f, P = signal.welch(data.astype(np.float64), fs=fs, nperseg=nper, axis=0)
    P = P.sum(axis=1)
    band = (f >= mains * 0.85) & (f <= mains * 1.15)
    if not band.any():
        return None
    pk = int(np.argmax(np.where(band, P, 0)))
    ratio = float(P[pk] / (np.median(P[band]) + 1e-30))
    peak = float(f[pk])
    if 0 < pk < len(P) - 1:               # parabola through the three bins around the peak: finer than one bin
        a, b, c = np.log(P[pk - 1:pk + 2] + 1e-30)
        if a - 2 * b + c < 0:
            peak += 0.5 * (a - c) / (a - 2 * b + c) * (f[1] - f[0])
    out = {"mains_hz": mains, "peak_hz": round(peak, 2), "prominence": round(ratio, 1),
           "detected": ratio > 30}
    if out["detected"] and abs(peak - mains) > 0.5:
        out["suggested_fs"] = float(round(fs * mains / peak))
    return out


def emg_quality(data, fs, rms):
    """Per channel: noise floor, signal-to-noise, mains share, clipping, flat line."""
    f, P = signal.welch(data.astype(np.float64), fs=fs, nperseg=int(min(len(data), 2 * fs)), axis=0)
    m = config.MAINS_HZ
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


def emg_summary(t, rms, mdf, names):
    """Per channel: amplitude, bursts, median-frequency trend (a fatigue indicator)."""
    dt = float(np.median(np.diff(t))) if len(t) > 1 else config.FEATURE_STEP_S
    minutes = max((t[-1] - t[0]) / 60.0, 1e-9)
    out = []
    for ch, name in enumerate(names):
        r = rms[:, ch]
        p10, p95 = np.percentile(r, [10, 95])
        thr = p10 + 0.3 * (p95 - p10)
        on = r > thr
        edges = np.flatnonzero(np.diff(on.astype(np.int8)))
        runs = np.split(on, edges + 1)
        min_len = max(1, int(round(0.1 / dt)))
        bursts = sum(1 for run in runs if run[0] and len(run) >= min_len)
        act = on & np.isfinite(mdf[:, ch])
        slope = None
        if act.sum() > 20:
            slope = float(np.polyfit(t[act] / 60.0, mdf[act, ch], 1)[0])
        out.append({
            "channel": ch, "name": name,
            "mean_rms_mv": round(float(r.mean()), 5), "peak_rms_mv": round(float(np.percentile(r, 99)), 5),
            "threshold_mv": round(float(thr), 5),
            "bursts": int(bursts), "bursts_per_min": round(bursts / minutes, 1),
            "active_share": round(float(on.mean()), 3),
            "mdf_hz": round(float(np.nanmean(mdf[act, ch])), 1) if act.any() else None,
            "mdf_slope_hz_per_min": round(slope, 2) if slope is not None else None,
        })
    return out


def resistance_summary(df):
    t = df["t_s"].to_numpy()
    out = {"rows": int(len(df)), "duration_s": round(float(t[-1] - t[0]), 2),
           "rate_hz": round(float((len(t) - 1) / (t[-1] - t[0])), 2) if t[-1] > t[0] else None}

    def stat(col, key):
        v = df[col].to_numpy(dtype=float)
        if np.isfinite(v).any():
            out[key + "_mean"] = round(float(np.nanmean(v)), 3)
            out[key + "_max"] = round(float(np.nanmax(v)), 3)

    for col, key in [("torque_left", "torque_left"), ("torque_right", "torque_right"),
                     ("torque_total", "torque_total"), ("cadence_rpm", "cadence_rpm"),
                     ("power_w", "power_w"), ("resistance", "resistance")]:
        stat(col, key)
    L, R = df["torque_left"].to_numpy(float), df["torque_right"].to_numpy(float)
    if np.isfinite(L).any() and np.isfinite(R).any():
        lp, rp = np.nansum(np.clip(L, 0, None)), np.nansum(np.clip(R, 0, None))
        if lp + rp > 0:
            out["left_share_pct"] = round(float(100 * lp / (lp + rp)), 1)
    p = df["power_w"].to_numpy(float)
    if np.isfinite(p).any():
        out["work_kj"] = round(float(np.trapezoid(np.nan_to_num(p), t) / 1000), 3)
    a = df["angle_deg"].to_numpy(float)
    if np.isfinite(a).sum() > 10:
        un = np.unwrap(np.radians(a[np.isfinite(a)]))
        out["revolutions"] = round(float(abs(un[-1] - un[0]) / (2 * np.pi)), 1)
    return out


def crank_profile(t_feat, rms, names, res_df, bins=36):
    """Mean EMG RMS in each crank-angle bin: where in the pedal cycle each muscle works.
    Also torque per bin. Needs the resistance file's crank angle and correct offsets."""
    a = res_df["angle_deg"].to_numpy(float)
    tr = res_df["t_s"].to_numpy(float)
    ok = np.isfinite(a)
    if ok.sum() < 20:
        return None
    un = np.unwrap(np.radians(a[ok]))
    inside = (t_feat >= tr[ok][0]) & (t_feat <= tr[ok][-1])
    if inside.sum() < bins * 3:
        return None
    ang = np.mod(np.degrees(np.interp(t_feat[inside], tr[ok], un)), 360.0)
    width = 360.0 / bins
    idx = np.minimum((ang // width).astype(int), bins - 1)
    count = np.bincount(idx, minlength=bins).astype(float)
    count[count == 0] = np.nan
    chans = []
    for ch, name in enumerate(names):
        m = np.bincount(idx, weights=rms[inside, ch].astype(float), minlength=bins) / count
        peak_bin = int(np.nanargmax(m))
        chans.append({"channel": ch, "name": name, "rms_mv": [None if np.isnan(v) else round(float(v), 5) for v in m],
                      "peak_angle_deg": round((peak_bin + 0.5) * width, 1)})
    out = {"bin_deg": width, "angles": [round((i + 0.5) * width, 1) for i in range(bins)], "channels": chans}
    idx_r = np.minimum((a[ok] // width).astype(int), bins - 1)
    cr = np.bincount(idx_r, minlength=bins).astype(float)
    cr[cr == 0] = np.nan
    for col in ("torque_left", "torque_right", "torque_total"):
        v = res_df[col].to_numpy(float)[ok]
        if np.isfinite(v).any():
            m = np.bincount(idx_r, weights=np.nan_to_num(v), minlength=bins) / cr
            out[col] = [None if np.isnan(x) else round(float(x), 3) for x in m]
    return out
