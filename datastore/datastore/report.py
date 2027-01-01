"""Muscle report for one record: each muscle through the pedal cycle against normal values,
scores (-10..10) by pedalling phase, muscle status, body stability from the side view,
figures, and a PDF.  Written for the record's Analysis page (job kind "report").

What it uses
    EMG         the raw EMG file (20-450 Hz band-pass, 200 ms RMS envelope), record clock = EMG sample 0
    crank angle crank_sample (measured in the side video by crank.py), on the record clock
    sync        the stored video offset is refined by the "push" method: a weak rider's crank
                speed surges after every push, so the knee-extensor EMG bursts and the cadence
                ripple of the video must line up (start-up included, which removes the one-turn
                ambiguity); the speed peak lags the EMG peak by about 1/8 turn + 0.08 s; of the two
                half-turn candidates the one that puts the knee extensors in the downstroke is taken.
    normal      healthy adults, moderate load (Hug & Dorel 2009 and others): % of own peak at
                8 crank angles, and typical peak / resting multiples.
    stability   BlazePose on the side-view proxy video (head, shoulders, hips), normalised by trunk
                length and split into the movement that repeats with the turn, a 5 s slow shift and
                the turn-to-turn scatter (smaller = steadier). The side view gives fore-aft and
                vertical movement only.

Angle convention: 0 deg = that leg's pedal at the top (TDC), 90 = forward; left = right + 180.
Phases: push early 0-90, push late 90-180, recovery early 180-270, recovery late 270-360."""
import io
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt, medfilt, savgol_filter

import config

# --------------------------------------------------------------------------- normal values

NORM_PCT = {"VM": [75, 100, 75, 20, 5, 0, 5, 40], "VL": [70, 100, 80, 20, 5, 0, 5, 30],
            "RF": [80, 100, 60, 15, 5, 5, 25, 55], "SOL": [40, 80, 100, 80, 40, 10, 5, 15],
            "GAS": [15, 50, 90, 100, 80, 45, 15, 10], "TA": [100, 60, 20, 10, 5, 10, 40, 85],
            "BF": [10, 35, 80, 100, 70, 30, 10, 5], "GMAX": [40, 85, 100, 50, 10, 0, 0, 15]}
NORM_MULT = {"VM": 20, "VL": 20, "RF": 14, "SOL": 10, "GAS": 16, "TA": 6, "BF": 10, "GMAX": 10}
NORM_ONOFF = {"VM": (305, 115), "VL": (330, 125), "RF": (280, 110), "SOL": (340, 205),
              "GAS": (30, 265), "TA": (280, 75), "BF": (30, 230), "GMAX": (340, 130)}
ZH = {"VM": "股內側肌", "VL": "股外側肌", "RF": "股直肌", "SOL": "比目魚肌", "GAS": "腓腸肌",
      "TA": "脛前肌", "BF": "股二頭肌", "GMAX": "臀大肌"}
EN = {"VM": "vastus medialis", "VL": "vastus lateralis", "RF": "rectus femoris", "SOL": "soleus",
      "GAS": "gastrocnemius", "TA": "tibialis anterior", "BF": "biceps femoris", "GMAX": "gluteus maximus"}
PHASES = [("push_early", "推蹬前期", 0, 90), ("push_late", "推蹬後期", 90, 180),
          ("recovery_early", "回拉前期", 180, 270), ("recovery_late", "回拉後期", 270, 360)]
ANG8 = [0, 45, 90, 135, 180, 225, 270, 315]
NOISY_BASE_UV = 30.0          # a resting baseline above this is an electrode problem, not a muscle
ANG10 = np.arange(5, 360, 10)

_MUSCLE_KEYS = [("vastus_med", "VM"), ("vastus med", "VM"), ("vm", "VM"), ("股內側", "VM"),
                ("vastus_lat", "VL"), ("vastus lat", "VL"), ("vl", "VL"), ("股外側", "VL"),
                ("rectus", "RF"), ("rf", "RF"), ("股直", "RF"),
                ("soleus", "SOL"), ("sol", "SOL"), ("比目魚", "SOL"),
                ("gastro", "GAS"), ("gas", "GAS"), ("gm", "GAS"), ("腓腸", "GAS"),
                ("tibialis", "TA"), ("ta", "TA"), ("脛前", "TA"),
                ("biceps", "BF"), ("bf", "BF"), ("股二頭", "BF"),
                ("glut", "GMAX"), ("gmax", "GMAX"), ("臀大", "GMAX")]


def muscle_of(name):
    """channel name -> (muscle code or None, side 'R'|'L'|None)."""
    s = name.strip()
    low = s.lower()
    side = None
    if re.search(r"(^|[^a-z])r($|[^a-z])|right|右|[-_ ]r\b", low):
        side = "R"
    if re.search(r"(^|[^a-z])l($|[^a-z])|left|左|[-_ ]l\b", low):
        side = "L" if side is None else side
    if "右" in s:
        side = "R"
    elif "左" in s:
        side = "L"
    code = None
    for key, c in _MUSCLE_KEYS:
        if key in low or key in s:
            if len(key) <= 3 and not re.search(r"(^|[^a-z])" + key + r"($|[^a-z])", low) and key not in s:
                continue
            code = c
            break
    return code, side


def label(code, side, name):
    if code is None:
        return name
    zh = ("右" if side == "R" else "左" if side == "L" else "") + ZH[code]
    en = ("R " if side == "R" else "L " if side == "L" else "") + EN[code]
    return f"{code}{'-' + side if side else ''} {zh} ({en})"


# --------------------------------------------------------------------------- helpers

def envelope(x, fs, win_s=0.2):
    b, a = butter(4, [20 / (fs / 2), min(450, 0.45 * fs) / (fs / 2)], "band")
    xf = filtfilt(b, a, x)
    n = max(3, int(win_s * fs))
    return np.sqrt(np.convolve(xf ** 2, np.ones(n) / n, "same"))


def _score_log(ratio, span=2.0):
    return float(np.clip(10 * np.log2(max(ratio, 1e-9)) / span, -10, 10))


def _norm_profile(code):
    x = np.array(ANG8 + [360]); y = np.array(NORM_PCT[code] + [NORM_PCT[code][0]])
    return np.interp(ANG10, x, y)


def _phase_means(p):
    return np.array([p[(ANG10 > lo) & (ANG10 < hi)].mean() for _, _, lo, hi in PHASES])


def _cmean(p):
    w = np.clip(p - p.min(), 0, None)
    if w.sum() <= 0:
        return float("nan")
    return float(np.degrees(np.angle(np.sum(w * np.exp(1j * np.radians(ANG10))))) % 360)


def _js(o):
    """numpy -> plain python for JSON."""
    if isinstance(o, dict):
        return {k: _js(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_js(v) for v in o]
    if isinstance(o, (np.floating, float)):
        return None if np.isnan(o) else round(float(o), 4)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, np.ndarray):
        return _js(o.tolist())
    if isinstance(o, np.bool_):
        return bool(o)
    return o


# --------------------------------------------------------------------------- sync refinement

def push_sync(t, env_quads, tv, cad, turn_s, max_shift=4.0):
    """Shift (s) to add to the crank time so that quadriceps bursts line up with the cadence ripple.
    env_quads: summed normalised envelope on the record clock t; tv, cad: crank time and cadence.
    -> dict(shift_s, r, candidates) ; the half-turn choice is made by the caller (downstroke share)."""
    g = np.arange(max(t[0], tv[0]) + 1, min(t[-1], tv[-1]) - 1, 0.02)
    if len(g) < 500:
        return None
    E = np.interp(g, t, env_quads)
    C = np.interp(g, tv, cad)
    fs = 50.0

    def hp(x, fc=0.25):
        bb, aa = butter(2, fc / (fs / 2), "high"); return filtfilt(bb, aa, x)

    def lp(x, fc=4.0):
        bb, aa = butter(2, fc / (fs / 2)); return filtfilt(bb, aa, x)
    Eh = lp(hp(E))
    offs = np.arange(-max_shift, max_shift, 0.02)
    rc = []
    for off in offs:          # crank time' = crank time + off  ->  cadence at record time g is C(g - off)
        Cv = np.interp(g - off, g, C, left=np.nan, right=np.nan)
        m = ~np.isnan(Cv)
        if m.sum() < 500:
            rc.append(-1); continue
        x = Eh[m]; y = lp(hp(Cv[m]))
        rc.append(float((x * y).sum() / np.sqrt((x ** 2).sum() * (y ** 2).sum() + 1e-12)))
    rc = np.array(rc)
    peaks = [(float(offs[i]), float(rc[i])) for i in range(1, len(rc) - 1) if rc[i] > rc[i - 1] and rc[i] > rc[i + 1]]
    peaks = sorted(peaks, key=lambda z: -z[1])[:8]
    delta = turn_s / 8 + 0.08                     # the speed peak comes this long after the EMG peak
    return {"candidates": [(o + delta, r) for o, r in peaks], "delta_s": delta}


# --------------------------------------------------------------------------- main computation

def compute(emg_t, emg, names, crank, video_offset_s, report=lambda f, m: None, refine_sync=True):
    """emg_t: record-clock time of EMG samples; emg: [n, ch] mV; names: channel names;
    crank: DataFrame(t_s, right_deg (0..360), cadence_rpm) on the record clock.
    -> result dict (JSON-able) + {'profiles': ...} for figures."""
    fs = 1.0 / np.median(np.diff(emg_t))
    chans = []
    for i, nm in enumerate(names):
        code, side = muscle_of(nm)
        chans.append({"i": i, "name": nm, "code": code, "side": side, "label": label(code, side, nm)})
    report(0.05, "EMG envelopes")
    env = {c["i"]: envelope(emg[:, c["i"]].astype(np.float64), fs) * 1000.0 for c in chans}   # µV
    t = emg_t
    # crank on the record clock, unwrapped
    tv = crank["t_s"].to_numpy(float)
    unw = np.degrees(np.unwrap(np.radians(crank["right_deg"].to_numpy(float))))
    cad = crank["cadence_rpm"].to_numpy(float) if "cadence_rpm" in crank else np.gradient(unw, tv) / 6.0
    cad = np.nan_to_num(cad)
    cad_med = float(np.nanmedian(cad[cad > 5])) if (cad > 5).any() else float("nan")
    turn_s = 60.0 / cad_med if cad_med and cad_med > 0 else 2.0
    # rest window: the 3 s with the least quadriceps activity in the first 12 s
    quad_idx = [c["i"] for c in chans if c["code"] in ("VM", "VL", "RF")]
    key_idx = [c["i"] for c in chans if c["code"] in ("VM", "VL")] or quad_idx or [c["i"] for c in chans]
    tot = sum(env[i] / np.median(env[i]) for i in key_idx)
    best = None
    for t0 in np.arange(t[0] + 0.3, min(t[0] + 12, t[-1] - 3), 0.1):
        m = (t >= t0) & (t < t0 + 3)
        v = tot[m].mean()
        if best is None or v < best[0]:
            best = (v, t0)
    rest = (t >= best[1]) & (t < best[1] + 3)
    base = {i: float(np.median(env[i][rest])) for i in env}

    # sync refinement
    sync = {"method": "stored video offset", "shift_s": 0.0}
    shift = 0.0
    if refine_sync and key_idx:
        report(0.15, "Refining the sync (quadriceps bursts against the cadence ripple)")
        ps = push_sync(t, tot, tv, cad, turn_s)
        if ps:
            def downstroke_share(sh):
                angR = np.interp(t, tv + sh, unw, left=np.nan, right=np.nan) % 360
                cadt = np.interp(t, tv + sh, cad, left=np.nan, right=np.nan)
                valid = (cadt > 0.6 * cad_med) & ~np.isnan(angR)
                shares = []
                for c in chans:
                    if c["code"] not in ("VM", "VL"):
                        continue
                    ang = angR if c["side"] == "R" else (angR + 180) % 360
                    pr = np.array([np.nanmean(env[c["i"]][valid & (ang >= lo) & (ang < lo + 10)]) for lo in range(0, 360, 10)])
                    w = np.clip(pr - np.nanmin(pr), 0, None)
                    shares.append(w[:18].sum() / max(w.sum(), 1e-9))
                return float(np.mean(shares)) if shares else 0.5
            scored = []
            for sh, r in ps["candidates"]:
                ds = downstroke_share(sh)
                scored.append((ds + 0.3 * r, sh, r, ds))
            scored.sort(reverse=True)
            _, shift, r, ds = scored[0]
            sync = {"method": "push sync (EMG bursts vs cadence ripple, speed-lag corrected, downstroke-constrained)",
                    "shift_s": round(float(shift), 3), "corr": round(float(r), 3), "downstroke_share": round(float(ds), 3),
                    "speed_lag_s": round(float(ps["delta_s"]), 3), "turn_s": round(turn_s, 3),
                    "candidates": [{"shift_s": round(s, 3), "corr": round(rr, 3), "downstroke_share": round(d, 3)} for _, s, rr, d in scored[:6]],
                    "uncertainty_deg": 30}
    tvs = tv + shift
    angR = np.interp(t, tvs, unw, left=np.nan, right=np.nan)
    cadt = np.interp(t, tvs, cad, left=np.nan, right=np.nan)
    valid = (cadt > 0.6 * cad_med) & ~np.isnan(angR)
    start = np.nanmin(angR[valid]) if valid.any() else 0
    valid &= angR > start + 720                     # drop the first two turns
    angR = angR % 360
    turns = float((np.nanmax(np.interp(t, tvs, unw, left=np.nan, right=np.nan)[valid]) - start - 720) / 360) if valid.any() else 0.0

    report(0.35, "Muscles through the pedal cycle")
    muscles = []
    profiles = {}
    for c in chans:
        i = c["i"]; x = env[i]; code = c["code"]
        ang = angR if c["side"] != "L" else (angR + 180) % 360
        prof10 = np.array([np.nanmean(x[valid & (ang >= lo) & (ang < lo + 10)]) for lo in range(0, 360, 10)])
        if np.isnan(prof10).all():
            continue
        prof10 = np.nan_to_num(prof10, nan=np.nanmean(prof10))
        b = base[i]; noisy = b > NOISY_BASE_UV
        pk = float(prof10.max())
        sec = np.array([float(np.nanmean(x[valid & (np.abs(((ang - A) + 180) % 360 - 180) <= 22.5)])) for A in ANG8])
        thr = prof10.min() + 0.5 * (prof10.max() - prof10.min()); on = prof10 > thr
        r_ = np.where(on & ~np.roll(on, 1))[0]; f_ = np.where(~on & np.roll(on, 1))[0]
        onoff = [int(r_[0] * 10), int(f_[0] * 10)] if len(r_) == 1 and len(f_) == 1 else None
        centre = _cmean(prof10)
        m = {"name": c["name"], "label": c["label"], "code": code, "side": c["side"], "baseline_uV": round(b, 1), "noisy": bool(noisy),
             "peak_uV": round(pk, 1), "peak_mult": round(pk / b, 1) if b > 0 else None, "peak_angle_deg": int(np.argmax(prof10) * 10 + 5),
             "centre_deg": round(centre), "onset_offset_deg": onoff, "modulation": round(float((prof10.max() - prof10.min()) / prof10.mean()), 2),
             "sector_pct": [round(100 * v / pk) for v in sec], "sector_mult": [round(v / b, 1) for v in sec]}
        if code in NORM_PCT:
            npf = _norm_profile(code); nrm = np.array(NORM_PCT[code])
            pm = _phase_means(prof10); nm_ = _phase_means(npf)
            ps_ = _phase_means(np.clip(prof10 - prof10.min(), 0, None)); ns_ = _phase_means(np.clip(npf - npf.min(), 0, None))
            share_m = ps_ / max(ps_.sum(), 1e-9); share_n = ns_ / ns_.sum()
            mult_m = pm / b; mult_n = NORM_MULT[code] * nm_ / 100
            ncentre = _cmean(npf); shift_deg = ((centre - ncentre) + 180) % 360 - 180
            m.update({"norm_centre_deg": round(ncentre), "shift_deg": round(shift_deg), "norm_onoff_deg": list(NORM_ONOFF[code]),
                      "norm_peak_mult": NORM_MULT[code], "norm_sector_pct": NORM_PCT[code],
                      "S_amp": None if noisy else round(_score_log(pk / b / NORM_MULT[code]), 1),
                      "S_timing": round(float(np.clip(-10 * shift_deg / 90, -10, 10)), 1),
                      "shape_r": round(float(np.corrcoef(100 * sec / pk, nrm)[0, 1]), 2),
                      "factor_pct": [round(float(100 * sec[k] / pk / nrm[k]), 2) if nrm[k] >= 5 else None for k in range(8)],
                      "phases": [{"key": PHASES[k][0], "name": PHASES[k][1], "share_pct": round(100 * share_m[k]), "norm_share_pct": round(100 * share_n[k]),
                                  "mult": round(float(mult_m[k]), 1), "norm_mult": round(float(mult_n[k]), 1),
                                  "S_dist": round(float(np.clip(10 * (share_m[k] - share_n[k]) / 0.25, -10, 10)), 1),
                                  "S_int": None if noisy else round(_score_log(mult_m[k] / max(mult_n[k], 1.5)), 1)} for k in range(4)]})
        muscles.append(m)
        profiles[c["name"]] = {"prof10": prof10, "norm": _norm_profile(code) if code in NORM_PCT else None, "label": c["label"], "m": m}
    result = {"cadence_rpm": round(cad_med, 1), "turn_s": round(turn_s, 2), "turns_analysed": round(float(turns), 1),
              "rest_window_s": [round(float(best[1]), 2), round(float(best[1] + 3), 2)], "video_offset_s": video_offset_s,
              "sync": sync, "phases": [{"key": k, "name": n, "deg": [lo, hi]} for k, n, lo, hi in PHASES],
              "angles": ANG8, "noisy_threshold_uV": NOISY_BASE_UV, "muscles": muscles,
              "normal": {"source": "healthy adults, moderate load (Hug & Dorel 2009 review; Ryan & Gregor 1992; Jorge & Hull 1986)",
                         "pct_at_angles": NORM_PCT, "peak_mult": NORM_MULT, "onset_offset": NORM_ONOFF},
              "scores": {"S_dist": "share of the muscle's activity in the phase minus the normal share, 2.5 points = 1",
                         "S_int": "log2 of (phase RMS / rest) over the normal expected multiple, 4x = ±10; not given for noisy channels",
                         "S_amp": "log2 of (peak / rest) over the normal peak multiple, 4x = ±10",
                         "S_timing": "activity centre vs normal centre, 9 deg = 1 point, negative = late"}}
    return result, profiles, (angR, valid)


# --------------------------------------------------------------------------- stability (side view)

def stability_side(video_path, crank, video_offset_s, sync_shift_s, found=None, report=lambda f, m: None):
    """Head / shoulder / hip movement of the rider in the side-view video, split into the part that
    repeats with the pedal turn, a slow shift and the turn-to-turn scatter. Units: % trunk length (deg for lean)."""
    import cv2
    from . import pose
    cap = cv2.VideoCapture(str(video_path))
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    n = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    # mask the side of the picture behind the rider (a helper standing close behind takes over the head and shoulders)
    xmask = None
    if found and found.get("crank_centre_px") and found.get("video"):
        scale = w / float(found["video"]["width"])
        cx = found["crank_centre_px"][0] * scale
        cl = (found.get("crank_length_px") or 75) * scale
        faces_right = "right" in str(found.get("rider_faces", "right"))
        xmask = ("lt", cx - 2.5 * cl) if faces_right else ("gt", cx + 2.5 * cl)

    def prep(f):
        if xmask is None:
            return f
        g = f.copy()
        if xmask[0] == "lt":
            g[:, :max(0, int(xmask[1]))] = (128, 128, 128)
        else:
            g[:, int(xmask[1]):] = (128, 128, 128)
        return g
    samples = []
    for i in np.linspace(0, n - 1, 9).astype(int):
        cap.set(cv2.CAP_PROP_POS_FRAMES, int(i)); ok, f = cap.read()
        if ok:
            samples.append(prep(f))
    rois = pose.find_people(samples)
    if not rois:
        return None
    est = pose.PoseEstimator()
    best = None
    for r in rois:
        pts = np.array([est.landmarks(f, r)[0][pose.R_ANKLE, :2] for f in samples])
        spread = float(np.std(pts, axis=0).sum())
        if best is None or spread > best[0]:
            best = (spread, r)
    roi = best[1]
    cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
    rows = []; i = 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % 2 == 0:
            ok, f = cap.retrieve()
            lm, conf = est.landmarks(prep(f), roi)
            rows.append([i / fps, lm[pose.NOSE, 0], lm[pose.NOSE, 1], (lm[pose.L_SHOULDER, 0] + lm[pose.R_SHOULDER, 0]) / 2,
                         (lm[pose.L_SHOULDER, 1] + lm[pose.R_SHOULDER, 1]) / 2, (lm[pose.L_HIP, 0] + lm[pose.R_HIP, 0]) / 2,
                         (lm[pose.L_HIP, 1] + lm[pose.R_HIP, 1]) / 2])
        if i % 600 == 0:
            report(0.6 + 0.2 * i / max(n, 1), "Body stability (side view)")
        i += 1
    d = np.array(rows)
    if len(d) < 100:
        return None
    t = d[:, 0]
    nx, ny, shx, shy, hpx, hpy = [medfilt(d[:, k], 7) for k in range(1, 7)]
    trunk = float(np.median(np.hypot(shx - hpx, shy - hpy)))
    lean = np.degrees(np.arctan2(shx - hpx, -(shy - hpy)))
    sig = {"head_x": 100 * (nx - nx.mean()) / trunk, "head_y": -100 * (ny - ny.mean()) / trunk,
           "shoulder_x": 100 * (shx - shx.mean()) / trunk, "shoulder_y": -100 * (shy - shy.mean()) / trunk,
           "hip_x": 100 * (hpx - hpx.mean()) / trunk, "hip_y": -100 * (hpy - hpy.mean()) / trunk, "trunk_lean_deg": lean - lean.mean()}
    names = {"head_x": "頭部前後 head fore-aft", "head_y": "頭部上下 head vertical", "shoulder_x": "肩前後 shoulder fore-aft",
             "shoulder_y": "肩上下 shoulder vertical", "hip_x": "髖前後 hip fore-aft", "hip_y": "髖上下 hip vertical",
             "trunk_lean_deg": "軀幹傾角 trunk lean (deg)"}
    # crank angle at video time: crank t_s (record clock) = video_t + video_offset ; refined by sync_shift
    tv_rec = crank["t_s"].to_numpy(float) + sync_shift_s
    unw = np.degrees(np.unwrap(np.radians(crank["right_deg"].to_numpy(float))))
    cadv = np.nan_to_num(crank["cadence_rpm"].to_numpy(float)) if "cadence_rpm" in crank else np.gradient(unw, tv_rec) / 6
    t_rec = t + video_offset_s
    ang = np.interp(t_rec, tv_rec, unw, left=np.nan, right=np.nan)
    cad = np.interp(t_rec, tv_rec, cadv, left=np.nan, right=np.nan)
    cm = np.nanmedian(cad[cad > 5]) if (cad > 5).any() else np.nan
    valid = (cad > 0.6 * cm) & ~np.isnan(ang)
    if valid.sum() < 100:
        return None
    valid &= ang > np.nanmin(ang[valid]) + 360
    fsv = 1 / np.median(np.diff(t)); win = int(5 * fsv)
    out = {"trunk_px": round(trunk, 1), "fps": round(fsv, 2), "mask_x": None if xmask is None else round(float(xmask[1])), "signals": []}
    curves = {}
    for k, x in sig.items():
        slow = pd.Series(x).rolling(win, center=True, min_periods=win // 2).mean().to_numpy()
        hp = x - slow
        cyc = np.array([np.nanmean(hp[valid & (ang % 360 >= lo) & (ang % 360 < lo + 10)]) for lo in range(0, 360, 10)])
        cyc = np.nan_to_num(cyc, nan=0.0)
        resid = hp - np.interp(ang % 360, ANG10, cyc, period=360)
        tn = np.floor((ang - np.nanmin(ang[valid])) / 360)
        rng = [float(np.ptp(x[valid & (tn == k_)])) for k_ in np.unique(tn[valid]) if (valid & (tn == k_)).sum() > 10]
        out["signals"].append({"key": k, "name": names[k], "unit": "deg" if k.endswith("deg") else "% trunk",
                               "cycle_amp": round(float(np.ptp(cyc)), 2), "slow_range": round(float(np.ptp(slow[valid])), 2),
                               "scatter_sd": round(float(np.nanstd(resid[valid])), 2),
                               "turn_range_median": round(float(np.median(rng)), 2) if rng else None,
                               "turn_range_cv": round(float(np.std(rng) / np.mean(rng)), 2) if rng and np.mean(rng) > 0 else None,
                               "cycle": [round(float(v), 2) for v in cyc]})
        curves[k] = (t, x)
    out["note"] = ("Side view: fore-aft and vertical only; sideways sway needs the front view. Pose jitter is about 1 % trunk "
                   "length and is included in the scatter. Positions are relative to each signal's own mean.")
    return out, curves


# --------------------------------------------------------------------------- figures

_FONT_FILES = [r"C:\Windows\Fonts\msjh.ttc", str(Path(__file__).resolve().parent.parent / "fonts" / "NotoSansCJKtc-Regular-subset.ttf"), r"C:\Windows\Fonts\msjhl.ttc", r"C:\Windows\Fonts\mingliu.ttc",
               "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
               "/System/Library/Fonts/PingFang.ttc"]


def _exists(p):
    try:
        return Path(p).exists()
    except OSError:
        return False


def _font():
    """A font with Chinese glyphs for matplotlib (Windows: Microsoft JhengHei; Linux: Noto Sans CJK)."""
    import matplotlib
    from matplotlib import font_manager as fm
    names = [f.name for f in fm.fontManager.ttflist]
    pick = next((n for n in ("Microsoft JhengHei", "Noto Sans CJK TC", "Noto Sans CJK JP", "Noto Sans CJK SC", "PingFang TC",
                             "Microsoft YaHei", "WenQuanYi Zen Hei") if n in names), None)
    if pick is None:
        for p in _FONT_FILES:
            if _exists(p):
                try:
                    fm.fontManager.addfont(p)
                    pick = fm.FontProperties(fname=p).get_name()
                    break
                except Exception:
                    continue
    if pick:
        matplotlib.rcParams["font.family"] = [pick, "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False


def figure_polar(result, profiles, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _font()
    keys = list(profiles)
    cols = 4; rows = int(np.ceil(len(keys) / cols)) or 1
    fig, axs = plt.subplots(rows, cols, figsize=(15, 3.3 * rows), subplot_kw={"projection": "polar"})
    axs = np.array(axs).reshape(-1)
    th = np.deg2rad(ANG10)
    for ax, k in zip(axs, keys):
        p = profiles[k]; pm = p["prof10"]; pm = 100 * pm / max(pm.max(), 1e-9); m = p["m"]
        ax.set_theta_zero_location("N"); ax.set_theta_direction(-1)
        ax.plot(np.r_[th, th[0]], np.r_[pm, pm[0]], color="#D55E00", lw=1.8, label="measured 實測")
        if p["norm"] is not None:
            ax.plot(np.r_[th, th[0]], np.r_[p["norm"], p["norm"][0]], color="#0072B2", lw=1.2, ls="--", label="normal 正常")
        ax.set_ylim(0, 105); ax.set_yticks([50, 100]); ax.tick_params(labelsize=7)
        ax.set_title(f"{p['label']}\npeak {m['peak_uV']:.0f} µV = {m['peak_mult']}× rest" + (f"  r={m['shape_r']:+.2f}" if "shape_r" in m else ""), fontsize=8)
    for ax in axs[len(keys):]:
        ax.set_visible(False)
    h, l = axs[0].get_legend_handles_labels()
    fig.legend(h, l, loc="upper right", fontsize=8, frameon=False, ncol=2)
    fig.suptitle(title, fontsize=11, x=0.02, ha="left")
    plt.tight_layout(rect=(0, 0, 1, 0.96))
    buf = io.BytesIO(); plt.savefig(buf, format="png", dpi=100); plt.close(fig)
    return buf.getvalue()


def figure_stability(stab, curves, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _font()
    fig, axs = plt.subplots(1, 2, figsize=(13, 4))
    for k, lab in [("hip_y", "hip vertical 髖上下"), ("shoulder_x", "shoulder fore-aft 肩前後"), ("head_x", "head fore-aft 頭前後")]:
        t, x = curves[k]; axs[0].plot(t, x, lw=0.6, label=lab)
    axs[0].set_xlabel("video time (s)"); axs[0].set_ylabel("% trunk length"); axs[0].legend(fontsize=7); axs[0].grid(alpha=.3)
    axs[0].set_title("body position over time (side view)", fontsize=9)
    for s in stab["signals"]:
        if s["key"] in ("hip_y", "shoulder_x", "head_x", "trunk_lean_deg"):
            axs[1].plot(ANG10, s["cycle"], label=s["name"])
    axs[1].set_xlabel("right crank angle (deg)"); axs[1].legend(fontsize=7); axs[1].grid(alpha=.3)
    axs[1].set_title("movement repeating with the pedal turn", fontsize=9)
    fig.suptitle(title, fontsize=11); plt.tight_layout()
    buf = io.BytesIO(); plt.savefig(buf, format="png", dpi=100); plt.close(fig)
    return buf.getvalue()


# --------------------------------------------------------------------------- PDF

def _pdf_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    bundled = Path(__file__).resolve().parent.parent / "fonts" / "NotoSansCJKtc-Regular-subset.ttf"
    cands = [("MSJH", r"C:\Windows\Fonts\msjh.ttc", 0), ("MSJH", r"C:\Windows\Fonts\msjh.ttf", 0),
             ("NotoTC", str(bundled), 0),
             ("NotoCJK", "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc", 2),
             ("NotoCJK", "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc", 2),
             ("MingLiU", r"C:\Windows\Fonts\mingliu.ttc", 0)]
    for name, path, idx in cands:
        if _exists(path):
            try:
                pdfmetrics.registerFont(TTFont(name, path, subfontIndex=idx))
                return name
            except Exception:
                continue
    try:                                      # no TrueType CJK font: a built-in CID font (the viewer supplies the glyphs)
        from reportlab.pdfbase.cidfonts import UnicodeCIDFont
        pdfmetrics.registerFont(UnicodeCIDFont("MSung-Light"))
        return "MSung-Light"
    except Exception:
        return "Helvetica"


def build_pdf(result, stab, images, out_path, rec_info):
    """images: dict name -> png bytes"""
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4, landscape
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import mm
    from reportlab.platypus import Image, PageBreak, Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle
    font = _pdf_font()
    H1 = ParagraphStyle("h1", fontName=font, fontSize=16, leading=20, spaceAfter=6)
    H2 = ParagraphStyle("h2", fontName=font, fontSize=12, leading=15, spaceBefore=8, spaceAfter=4)
    P = ParagraphStyle("p", fontName=font, fontSize=8.5, leading=11)
    S = ParagraphStyle("s", fontName=font, fontSize=7, leading=9)
    doc = SimpleDocTemplate(str(out_path), pagesize=landscape(A4), leftMargin=12 * mm, rightMargin=12 * mm, topMargin=10 * mm, bottomMargin=10 * mm)
    W = landscape(A4)[0] - 24 * mm
    ts = TableStyle([("FONT", (0, 0), (-1, -1), font, 7), ("GRID", (0, 0), (-1, -1), 0.25, colors.grey),
                     ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e8eef7")), ("VALIGN", (0, 0), (-1, -1), "MIDDLE")])
    el = [Paragraph(f"肌群踩踏分析報告 Muscle report — {rec_info['record_key']}", H1),
          Paragraph(f"受測者 subject {rec_info['subject_id']} · {rec_info['recorded_at']} · {result['cadence_rpm']} rpm · "
                    f"{result.get('power_w', '–')} W · {result['turns_analysed']} turns analysed · sync shift {result['sync'].get('shift_s', 0)} s "
                    f"({result['sync']['method']}) · angle uncertainty ±30°", P), Spacer(1, 4)]
    el.append(Paragraph("四期分數 Phase scores — S_dist / S_int（−10…+10；S_dist：此期活動佔比 − 正常佔比，2.5 點 = 1 分；S_int：此期 RMS/放鬆 vs 正常期望倍數，4 倍 = ±10；雜訊通道不給 S_int）", H2))
    head = ["肌肉 muscle"] + [f"{n} {lo}–{hi}°" for _, n, lo, hi in PHASES] + ["備註"]
    rows = [head]
    for m in result["muscles"]:
        if "phases" not in m:
            continue
        note = "雜訊 noisy" if m["noisy"] else ""
        rows.append([Paragraph(m["label"], S)] + [f"{p['S_dist']:+.1f} / {'—' if p['S_int'] is None else format(p['S_int'], '+.1f')}" for p in m["phases"]] + [note])
    el.append(Table(rows, colWidths=[W * 0.3] + [W * 0.13] * 4 + [W * 0.18], style=ts, repeatRows=1))
    el.append(Paragraph("整體指標 Overall — 峰值 ×放鬆（正常 ×）、S_amp、活動中心（正常）、偏移、S_timing（9° = 1 分，負 = 延後）、調變深度、形狀 r", H2))
    rows = [["肌肉 muscle", "基準 µV", "峰值 ×rest", "正常 ×", "S_amp", "中心°", "正常°", "偏移°", "S_timing", "調變", "形狀 r"]]
    for m in result["muscles"]:
        rows.append([Paragraph(m["label"], S), m["baseline_uV"], "雜訊" if m["noisy"] else m["peak_mult"], m.get("norm_peak_mult", "–"),
                     "—" if m.get("S_amp") is None else m["S_amp"], m["centre_deg"], m.get("norm_centre_deg", "–"),
                     "–" if "shift_deg" not in m else format(m["shift_deg"], "+d"), "–" if "S_timing" not in m else format(m["S_timing"], "+.1f"),
                     m["modulation"], "–" if "shape_r" not in m else format(m["shape_r"], "+.2f")])
    el.append(Table(rows, colWidths=[W * 0.28] + [W * 0.072] * 10, style=ts, repeatRows=1))
    el.append(PageBreak())
    if "polar" in images:
        el.append(Paragraph("各肌群極座標剖面（% 自身峰值；橙 = 實測，藍虛線 = 正常；0° = 該腳 TDC）", H2))
        el.append(Image(io.BytesIO(images["polar"]), width=W, height=W * 0.62, kind="proportional"))
        el.append(PageBreak())
    if stab:
        el.append(Paragraph("身體穩定度（側面影像） Body stability (side view) — 週期成分幅度 / 慢漂移 / 逐圈散佈 SD / 每圈範圍（CV）", H2))
        rows = [["訊號 signal", "unit", "cycle amp", "slow range", "scatter SD", "turn range (CV)"]]
        for s in stab["signals"]:
            rows.append([s["name"], s["unit"], s["cycle_amp"], s["slow_range"], s["scatter_sd"],
                         f"{s['turn_range_median']} ({s['turn_range_cv']})" if s["turn_range_median"] is not None else "–"])
        el.append(Table(rows, colWidths=[W * 0.3, W * 0.1, W * 0.15, W * 0.15, W * 0.15, W * 0.15], style=ts))
        el.append(Paragraph(stab["note"], S))
        if "stability" in images:
            el.append(Image(io.BytesIO(images["stability"]), width=W, height=W * 0.31, kind="proportional"))
    el.append(Spacer(1, 6))
    el.append(Paragraph("正常值：健康成人中等負載踩踏文獻共識（Hug & Dorel 2009 等），8 角度 % 峰值剖面與峰值倍數 VM/VL 20×、RF 14×、GAS 16×、SOL 10×、TA 6×。角度以影片量測的曲柄角為準，同步以推蹬法修正，不確定度約 ±30°。", S))
    doc.build(el)


# --------------------------------------------------------------------------- the job

def run(rid, report=lambda f, m: None, refine_sync=True):
    """Worker entry: compute and store the report of one record. Returns a message."""
    from . import db, parsers
    rec = db.q1("SELECT * FROM record WHERE id=%s", (rid,))
    files = db.q("SELECT * FROM record_file WHERE record_id=%s AND is_primary AND kind<>'proxy'", (rid,))
    prim = {f["kind"]: f for f in files}
    if "emg" not in prim:
        raise ValueError("No EMG file in this record.")
    crk = db.q("SELECT t_s, right_deg, cadence_rpm FROM crank_sample WHERE record_id=%s ORDER BY t_s", (rid,))
    if not crk:
        raise ValueError("No crank angle for this record (needs a side-view video processed by crank.py).")
    crank = pd.DataFrame(crk).astype(float)
    report(0.02, "Reading the EMG file")
    cn = db.q1("SELECT data FROM record_result WHERE record_id=%s AND name='channel_names'", (rid,))
    emg = parsers.parse_emg(config.STORAGE_DIR / prim["emg"]["rel_path"], config.DEFAULT_EMG_FS, cn["data"] if cn else None)
    fs = float(rec["emg_fs"] or emg.get("fs_file") or config.DEFAULT_EMG_FS)
    data = np.asarray(emg["data"], dtype=np.float64)
    t = np.arange(len(data)) / fs
    result, profiles, _ = compute(t, data, emg["names"], crank, float(rec["video_offset_s"] or 0), report, refine_sync)
    rs = db.q1("SELECT data FROM record_result WHERE record_id=%s AND name='resistance_summary'", (rid,))
    if rs and rs["data"].get("power_w_mean") is not None:
        result["power_w"] = round(float(rs["data"]["power_w_mean"]))
    va = db.q1("SELECT data FROM record_result WHERE record_id=%s AND name='video_analysis'", (rid,))
    found = va["data"] if va else None
    # side-view video: the proxy of the primary video when there is one
    stab = curves = None
    vid = db.q1("SELECT rel_path FROM record_file WHERE record_id=%s AND kind='proxy' ORDER BY id LIMIT 1", (rid,))
    if not vid and "video" in prim:
        vid = prim["video"]
    if vid:
        try:
            report(0.6, "Body stability (side view)")
            out = stability_side(config.STORAGE_DIR / vid["rel_path"], crank, float(rec["video_offset_s"] or 0),
                                 result["sync"].get("shift_s", 0.0), found, report)
            if out:
                stab, curves = out
        except Exception as e:                     # stability is optional
            result.setdefault("warnings", []).append(f"No side-view stability: {e}")
    result["stability"] = stab
    report(0.85, "Figures and PDF")
    title = f"{rec['record_key']}  ({result['cadence_rpm']} rpm): EMG by crank angle, % of own peak, vs normal"
    images = {"polar": figure_polar(result, profiles, title)}
    if stab:
        images["stability"] = figure_stability(stab, curves, f"{rec['record_key']}: body stability (side view)")
    out_dir = config.STORAGE_DIR / "records" / rec["record_key"] / "derived" / "report"
    out_dir.mkdir(parents=True, exist_ok=True)
    for k, png in images.items():
        (out_dir / f"{k}.png").write_bytes(png)
    info = {"record_key": rec["record_key"], "subject_id": rec["subject_id"], "recorded_at": rec["recorded_at"].strftime("%Y-%m-%d %H:%M")}
    pdf_path = out_dir / "report.pdf"
    try:
        build_pdf(result, stab, images, pdf_path, info)
        result["pdf"] = "report.pdf"
    except Exception as e:
        result.setdefault("warnings", []).append(f"PDF not built: {e}")
    result["images"] = list(images)
    result["profiles10"] = {k: [round(float(v), 2) for v in p["prof10"]] for k, p in profiles.items()}
    (out_dir / "report.json").write_text(json.dumps(_js(result), ensure_ascii=False, indent=1), encoding="utf-8")
    db.ex("""INSERT INTO record_result (record_id, name, data) VALUES (%s, 'muscle_report', %s)
             ON CONFLICT (record_id, name) DO UPDATE SET data=EXCLUDED.data, created_at=now()""", (rid, json.dumps(_js(result))))
    report(1.0, "Report ready")
    return f"Muscle report: {len(result['muscles'])} channels, sync shift {result['sync'].get('shift_s', 0)} s"
