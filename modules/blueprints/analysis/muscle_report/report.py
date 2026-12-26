"""Muscle report for one record: each muscle through the pedal cycle against normal values,
scores (-10..10) by pedalling phase, muscle status, figures, and a PDF.

What it uses
    EMG         the raw EMG file (20-450 Hz band-pass, 200 ms RMS envelope), EMG sample 0 = 0 s
    crank angle measured in the side video by the video analysis, already on the EMG clock
    normal      healthy adults, moderate load (Hug & Dorel 2009 and others): % of own peak at
                8 crank angles, and typical peak / resting multiples.
    stability   the side-view result of the video analysis, shown in the PDF.

Angle convention: 0 deg = that leg's pedal at the top (TDC), 90 = forward; left = right + 180.
Phases: push early 0-90, push late 90-180, recovery early 180-270, recovery late 270-360."""
import io
import re
from pathlib import Path

import numpy as np
from scipy.signal import butter, filtfilt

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


# --------------------------------------------------------------------------- main computation

def compute(emg_t, emg, names, crank):
    """emg_t: time of EMG samples; emg: [n, ch] mV; names: channel names;
    crank: DataFrame(t_s, right_deg (unwrapped), cadence_rpm) on the same clock.
    -> result dict (JSON-able), profiles for the figures."""
    fs = 1.0 / np.median(np.diff(emg_t))
    chans = []
    for i, nm in enumerate(names):
        code, side = muscle_of(nm)
        chans.append({"i": i, "name": nm, "code": code, "side": side, "label": label(code, side, nm)})
    env = {c["i"]: envelope(emg[:, c["i"]].astype(np.float64), fs) * 1000.0 for c in chans}   # µV
    t = emg_t
    tv, unw, cad = (crank[key].to_numpy(float) for key in ("t_s", "right_deg", "cadence_rpm"))
    cad_med = float(np.median(cad[cad > 5])) if (cad > 5).any() else float("nan")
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

    angR = np.interp(t, tv, unw, left=np.nan, right=np.nan)
    cadt = np.interp(t, tv, cad, left=np.nan, right=np.nan)
    valid = (cadt > 0.6 * cad_med) & ~np.isnan(angR)
    start = np.nanmin(angR[valid]) if valid.any() else 0
    valid &= angR > start + 720                     # drop the first two turns
    turns = float((angR[valid].max() - start - 720) / 360) if valid.any() else 0.0
    angR = angR % 360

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
    # S_dist   share of the muscle's activity in the phase minus the normal share, 2.5 points = 1
    # S_int    log2 of (phase RMS / rest) over the normal expected multiple, 4x = ±10; not given for noisy channels
    # S_amp    log2 of (peak / rest) over the normal peak multiple, 4x = ±10
    # S_timing activity centre vs normal centre, 9 deg = 1 point, negative = late
    result = {"cadence_rpm": round(cad_med, 1), "turns_analysed": round(turns, 1),
              "phases": [{"key": k, "name": n, "deg": [lo, hi]} for k, n, lo, hi in PHASES], "muscles": muscles}
    return result, profiles


# --------------------------------------------------------------------------- figures

_FONT_FILES = [r"C:\Windows\Fonts\msjh.ttc", r"C:\Windows\Fonts\msjhl.ttc", r"C:\Windows\Fonts\mingliu.ttc",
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


STABILITY_NAMES = {"head_x": "頭部前後 head fore-aft", "head_y": "頭部上下 head vertical",
                   "shoulder_x": "肩前後 shoulder fore-aft", "shoulder_y": "肩上下 shoulder vertical",
                   "hip_x": "髖前後 hip fore-aft", "hip_y": "髖上下 hip vertical", "trunk_lean": "軀幹傾角 trunk lean"}


def figure_stability(stability, title):
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    _font()
    fig, axs = plt.subplots(1, 2, figsize=(13, 4))
    for key, points in stability["series"].items():
        t, x = np.array(points, float).T
        axs[0].plot(t, x, lw=0.6, label=STABILITY_NAMES[key])
    axs[0].set_xlabel("video time (s)"); axs[0].set_ylabel("% trunk length"); axs[0].legend(fontsize=7); axs[0].grid(alpha=.3)
    axs[0].set_title("body position over time (side view)", fontsize=9)
    for s in stability["signals"]:
        if s["key"] in stability["series"]:
            axs[1].plot(ANG10, s["cycle"], label=STABILITY_NAMES[s["key"]])
    axs[1].set_xlabel("right crank angle (deg)"); axs[1].legend(fontsize=7); axs[1].grid(alpha=.3)
    axs[1].set_title("movement repeating with the pedal turn", fontsize=9)
    fig.suptitle(title, fontsize=11); plt.tight_layout()
    buf = io.BytesIO(); plt.savefig(buf, format="png", dpi=100); plt.close(fig)
    return buf.getvalue()


# --------------------------------------------------------------------------- PDF

def _pdf_font():
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    cands = [("MSJH", r"C:\Windows\Fonts\msjh.ttc", 0), ("MSJH", r"C:\Windows\Fonts\msjh.ttf", 0),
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


def build_pdf(result, placed, stability, images, out_path, rec_info):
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
                    f"{result.get('power_w', '–')} W · {result['turns_analysed']} turns analysed · video starts at EMG {placed['video_offset_s']:.2f} s", P), Spacer(1, 4)]
    el.append(Paragraph("四期分數 Phase scores — S_dist / S_int（-10…+10；S_dist：此期活動佔比 - 正常佔比，2.5 點 = 1 分；S_int：此期 RMS/放鬆 vs 正常期望倍數，4 倍 = ±10；雜訊通道不給 S_int）", H2))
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
    if "stability" in images:
        el.append(Paragraph("身體穩定度（側面影像） Body stability (side view) — 週期成分幅度 / 慢漂移 / 逐圈散佈 SD / 每圈範圍（CV）", H2))
        rows = [["訊號 signal", "unit", "cycle amp", "slow range", "scatter SD", "turn range (CV)"]]
        for s in stability["signals"]:
            rows.append([STABILITY_NAMES[s["key"]], "deg" if s["unit"] == "deg" else "% trunk", s["cycle_amp"], s["slow_range"], s["scatter_sd"],
                         f"{s['turn_range_median']} ({s['turn_range_cv']})" if s["turn_range_median"] is not None else "–"])
        el.append(Table(rows, colWidths=[W * 0.3, W * 0.1, W * 0.15, W * 0.15, W * 0.15, W * 0.15], style=ts))
        el.append(Image(io.BytesIO(images["stability"]), width=W, height=W * 0.31, kind="proportional"))
    el.append(Spacer(1, 6))
    el.append(Paragraph("正常值：健康成人中等負載踩踏文獻共識（Hug & Dorel 2009 等），8 角度 % 峰值剖面與峰值倍數 VM/VL 20×、RF 14×、GAS 16×、SOL 10×、TA 6×。角度為影片量測的踩踏角度。", S))
    doc.build(el)
