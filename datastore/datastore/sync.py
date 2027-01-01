"""Putting the video, the pedal power meter and the EMG on one clock, without a sync event.

What is used
    Cameras    Their sound tracks. The same sounds are on both; the shift that lines them
               up is the time between the two files (GCC-PHAT cross-correlation).
    Video and  The power meter reports, for every turn of the crank, the count of turns and
    pedal      the time of the turn on its own clock (1/1024 s; Bluetooth Cycling Power
               "crank revolution data": the columns crank_revolutions and crank_event_time).
               It marks each turn at the same crank position. The video gives the crank
               angle at every instant. So there is exactly one shift of the video against
               the meter's clock at which the crank is at one and the same angle at every
               reported turn. That shift is found by trying shifts and keeping the one with
               the least scatter of the angle (a second pass also allows the meter's clock
               to run slightly fast or slow).
    Pedal and  The recording program stamps each message from the meter with its own clock
    program    (session_seconds). A message can only arrive after the turn it reports, so the
               smallest "arrival minus turn time" is the offset between the two clocks, to
               within the shortest radio delay (some tens of milliseconds).
    EMG and    Written by the same program. Its time zero is taken as the program's time
    resistance zero, and that is then examined: muscle bursts against crank angle.

All results are in seconds of the program clock ("session time"), which is also EMG time."""
import subprocess

import numpy as np

from . import crank

AUDIO_FS = 8000


# --------------------------------------------------------------------------- cameras

def audio(path, seconds=None):
    exe = crank.ffmpeg_exe()
    if not exe:
        return None
    cmd = [exe, "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", str(AUDIO_FS)]
    if seconds:
        cmd += ["-t", str(seconds)]
    r = subprocess.run(cmd + ["-f", "s16le", "-"], capture_output=True)
    x = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32)
    return x if len(x) > AUDIO_FS else None


def _gcc(a, b, max_lag_s):
    n = 1 << int(np.ceil(np.log2(len(a) + len(b))))
    r = np.fft.rfft(a, n) * np.conj(np.fft.rfft(b, n))
    r /= np.abs(r) + 1e-9
    cc = np.fft.irfft(r, n)
    m = int(max_lag_s * AUDIO_FS)
    cc = np.r_[cc[-m:], cc[:m + 1]]
    k = int(np.argmax(cc))
    return (k - m) / AUDIO_FS, float(cc[k] / (cc.std() + 1e-12))


def camera_lag(path_a, path_b, max_lag_s=15.0):
    """-> dict(lag_s, ...). lag_s = how many seconds LATER camera b started recording than
    camera a (a sound at time t in b's file is at time t + lag_s in a's file)."""
    a, b = audio(path_a), audio(path_b)
    if a is None or b is None:
        return None
    n = min(len(a), len(b))
    whole, peak = _gcc(a[:n], b[:n], max_lag_s)
    parts = []
    w = 20 * AUDIO_FS
    for s in range(0, n - w, w):                            # the same again on 20 s pieces: do they agree?
        lag, q = _gcc(a[s:s + w], b[s:s + w], max_lag_s)
        parts.append(lag)
    parts = np.array(parts)
    agree = parts[np.abs(parts - whole) < 0.05] if len(parts) else parts
    return {"lag_s": round(float(whole), 4), "peak_over_noise": round(peak, 1),
            "pieces_agreeing": f"{len(agree)} of {len(parts)}",
            "spread_s": round(float(agree.std()), 4) if len(agree) > 1 else None,
            "reliable": bool(peak > 8 and len(parts) > 0 and len(agree) >= 0.6 * len(parts))}


# --------------------------------------------------------------------------- pedal power meter

def crank_events(ped):
    """From the Pedal table (pandas): every reported turn of the crank.
    -> dict(e = time on the meter's clock [s, from its first row], n = count of turns,
            arrival = program time the message came in) or None if the columns are missing."""
    cols = {c.lower(): c for c in ped.columns}
    need = ("crank_revolutions", "crank_event_time")
    tcol = cols.get("session_seconds") or cols.get("time_seconds")
    if not all(k in cols for k in need) or tcol is None:
        return None
    rev = ped[cols["crank_revolutions"]].to_numpy(dtype=np.int64)
    et = ped[cols["crank_event_time"]].to_numpy(dtype=np.int64)
    e = np.cumsum(np.r_[0, np.diff(et) % 65536]) / 1024.0   # both counters wrap at 65536
    n = np.cumsum(np.r_[0, np.diff(rev) % 65536])
    new = np.r_[False, np.diff(n) > 0]
    if new.sum() < 10:
        return None
    return {"e": e[new], "n": n[new].astype(np.float64), "arrival": ped[tcol].to_numpy(dtype=np.float64)[new]}


def video_to_meter(t_video, angle, ev, mark_deg=None, min_share=0.6):
    """Find a, b with  video time = a + b * meter time.
    angle: unwrapped crank angle [deg] at t_video. At the right shift, angle(a + b e_i) - 360 n_i
    is the same for every reported turn i.

    The shift is only fixed by the turns alone when the cadence changes during the recording
    (a start-up, a slow-down): at a steady cadence every shift fits about equally well. The
    result is called decisive when it stands clear of every other shift. When it is not, and
    mark_deg is given (the crank position at which this meter marks a turn, known from
    decisive recordings), the shift is the one that puts the turns at that position."""
    e, n = ev["e"], ev["n"]
    dur = t_video[-1]

    def scatter(a, b=1.0):
        tv = a + b * e
        ok = (tv > t_video[0] + 0.5) & (tv < dur - 0.5)
        if ok.sum() < min_share * len(e):
            return 1e9, None, ok
        r = np.interp(tv[ok], t_video, angle) - 360.0 * n[ok]
        med = np.median(r)
        return 1.4826 * np.median(np.abs(r - med)), med, ok

    # 1. every shift that keeps most turns inside the video, in steps of 10 ms
    grid = np.arange(-e[-1], dur, 0.01)
    got = [scatter(a) for a in grid]
    sc = np.array([g[0] for g in got])
    md = np.array([np.nan if g[1] is None else g[1] for g in got])
    a0 = float(grid[int(np.argmin(sc))])
    best = (float(sc.min()), a0, 1.0)
    # 2. finer, and let the meter's clock run up to 0.5 % fast or slow
    for b in np.arange(0.995, 1.00501, 0.0005):
        for a in np.arange(a0 - 0.6, a0 + 0.6, 0.004):
            v = scatter(a, b)[0]
            if v < best[0]:
                best = (v, float(a), float(b))
    v, a, b = best
    far = np.abs(grid - a0) > 0.5
    second = float(sc[far].min()) if far.any() else None
    used = int(scatter(a, b)[2].sum())
    decisive = bool(v < 8 and used >= 40 and (second is None or second >= 2.5 * max(v, 0.5)))
    placed_by = "crank turns alone"
    if not decisive and mark_deg is not None:
        # 3. the shifts that put the turns at the meter's mark; of those, the one that fits best
        off = np.abs((md - mark_deg + 180.0) % 360.0 - 180.0)
        cand = np.where((off < 6.0) & (sc < 1e8))[0]
        if len(cand):
            a1 = float(grid[cand[int(np.argmin(sc[cand]))]])
            fine = [(abs((scatter(x)[1] - mark_deg + 180.0) % 360.0 - 180.0), x) for x in np.arange(a1 - 0.06, a1 + 0.06, 0.002)
                    if scatter(x)[1] is not None]
            a, b = float(min(fine)[1]), 1.0
            v = scatter(a, b)[0]
            placed_by = "the meter's mark"
    _, med, ok = scatter(a, b)
    r = np.interp((a + b * e)[ok], t_video, angle) - 360.0 * n[ok] - med
    speed = float(np.median(np.gradient(angle, t_video)[(t_video > a + b * e[ok][0]) & (t_video < a + b * e[ok][-1])]))
    return {"a": a, "b": b, "turns_used": int(ok.sum()), "turns_reported": int(len(e)),
            "scatter_deg": round(float(v), 2), "scatter_ms": round(float(v) / max(speed, 1e-6) * 1000, 1),
            "worst_deg": round(float(np.max(np.abs(r))), 1),
            "next_best_scatter_deg": None if second is None else round(second, 1),
            "meter_marks_turn_at_deg": round(float(med % 360.0), 1),
            "meter_clock_rate": round(b, 5), "decisive": decisive, "placed_by": placed_by,
            "mark_deg_known": None if mark_deg is None else round(float(mark_deg), 1)}


def meter_to_program(ev, b=1.0):
    """Offset c with  program time = b * meter time + c  (smallest arrival delay)."""
    d = ev["arrival"] - b * ev["e"]
    c = float(d.min())
    late = d - c
    return {"c": c, "delay_median_s": round(float(np.median(late)), 3), "delay_max_s": round(float(late.max()), 3),
            "messages_within_50ms_of_fastest": int((late < 0.05).sum())}


# --------------------------------------------------------------------------- EMG against the crank

def bursts_by_angle(t_feat, rms, names, t_angle, right_deg, left_deg):
    """Where in the turn each muscle is most active, with the crank of its own leg as the
    reference (names ending in _L / ' L' / starting with L use the left crank).
    -> list of dict(name, crank, centre_deg, sharpness 0..1, first_half_deg, second_half_deg)"""
    out = []
    lo, hi = max(t_feat[0], t_angle[0]) + 3, min(t_feat[-1], t_angle[-1]) - 1
    m = (t_feat > lo) & (t_feat < hi)
    if m.sum() < 200:
        return out
    tt = t_feat[m]
    for c, name in enumerate(names):
        low = name.lower().replace(" ", "_")
        left = low.endswith("_l") or low.startswith("l_") or "left" in low
        ang = np.radians(np.interp(tt, t_angle, left_deg if left else right_deg))
        w = rms[m, c] - np.percentile(rms[m, c], 10)
        w = np.clip(w, 0, None)
        if w.sum() <= 0:
            continue
        z = (w * np.exp(1j * ang)).sum() / w.sum()
        h = len(tt) // 2
        z1 = (w[:h] * np.exp(1j * ang[:h])).sum() / (w[:h].sum() + 1e-12)
        z2 = (w[h:] * np.exp(1j * ang[h:])).sum() / (w[h:].sum() + 1e-12)
        out.append({"name": name, "crank": "left" if left else "right",
                    "centre_deg": round(float(np.degrees(np.angle(z)) % 360), 1), "sharpness": round(float(abs(z)), 2),
                    "first_half_deg": round(float(np.degrees(np.angle(z1)) % 360), 1),
                    "second_half_deg": round(float(np.degrees(np.angle(z2)) % 360), 1)})
    return out


def drift_deg(bursts, min_sharpness=0.25):
    """Median change of the burst position from the first to the second half of the recording."""
    d = [((b["second_half_deg"] - b["first_half_deg"] + 180) % 360) - 180 for b in bursts if b["sharpness"] >= min_sharpness]
    return (round(float(np.median(d)), 1), len(d)) if d else (None, 0)
