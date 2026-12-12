"""影片踩踏週期與 EMG 的整合：時間對齊、踩踏角度換算、逐圈特徵與前後段比較。"""
from __future__ import annotations

import re
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import butter, filtfilt, iirnotch, sosfiltfilt, welch
from scipy.stats import linregress, mannwhitneyu
from modules.services.video_store import CYCLE_REPORT_VERSION

MUSCLES = {"BF": "股二頭肌", "VM": "股內側肌", "RF": "股直肌", "VL": "股外側肌",
           "TA": "脛前肌", "GAS": "腓腸肌", "SOL": "比目魚肌"}
MUSCLE_KEYS = {"BF": "biceps", "VM": "vastus medialis", "RF": "rectus", "VL": "vastus lateralis",
               "TA": "tibialis", "GAS": "gastroc", "SOL": "soleus"}


def muscle_key(name: str) -> str | None:
    normalized = re.sub(r"[_-]+", " ", name.casefold())
    return next((key for key, token in MUSCLE_KEYS.items() if token in normalized), None)


def _emg(path: Path):
    """讀取原始 EMG CSV，並檢查時間遞增、取樣率與缺漏值。"""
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
    clock = frame["clock_epoch_s"].to_numpy(dtype=float) if "clock_epoch_s" in frame else None
    return t, values, names, fs, clock


def _filter(values, fs):
    """零相位濾波：20–450 Hz 帶通加 60 Hz 陷波；整流後 6 Hz 低通為包絡線。"""
    band = butter(4, [20, 450], fs=fs, btype="band", output="sos")
    notch_b, notch_a = iirnotch(60, 30, fs)
    low = butter(4, 6, fs=fs, btype="low", output="sos")
    filtered = np.column_stack([filtfilt(notch_b, notch_a, sosfiltfilt(band, values[:, i]))
                                for i in range(values.shape[1])])
    envelope = np.column_stack([sosfiltfilt(low, np.abs(filtered[:, i]))
                                for i in range(values.shape[1])])
    return filtered, envelope


def _side_name(name: str, side: str) -> str:
    if re.match(r"^(?:[LR]_)?S\d+(?:_[LR])?_", name, flags=re.IGNORECASE):
        return name
    return re.sub(r"_[RL]$", "", name, flags=re.IGNORECASE) + f"_{side}"


def _angle_mean(degrees: np.ndarray, weights: np.ndarray | None = None) -> float:
    """角度的（加權）圓形平均，避免 359° 與 1° 平均成 180°。"""
    vector = np.sum((np.ones_like(degrees) if weights is None else weights) * np.exp(1j * np.radians(degrees)))
    return float(np.degrees(np.angle(vector)) % 360)


def cycle_angles(times: np.ndarray, start: float, end: float, crank: dict | None) -> tuple[np.ndarray, bool]:
    """把時間換成踩踏角度（最高點 0°、最低點 180°）。

    影片量測的曲柄角度可用時以它內插，否則依時間比例估計；第二個回傳值表示是否為量測值。
    """
    fraction = (times - start) / (end - start)
    if crank:
        t, angle = np.asarray(crank["t"], float), np.asarray(crank["angle"], float)
        inside = (t >= start - .1) & (t <= end + .1)
        if (inside.sum() >= 8 and np.max(np.diff(t[inside])) <= .3
                and np.min(np.diff(angle[inside])) > -10):
            a, b = np.interp([start, end], t, angle)
            if abs(b - a - 360) < 60:
                progress = (np.interp(times, t, angle) - a) / (b - a)
                return (180 + 360 * np.clip(progress, 0, 1 - 1e-9)) % 360, True
    return (180 + 360 * np.clip(fraction, 0, 1 - 1e-9)) % 360, False


# 踏板回報「完成一圈」時的右腳角度、按下錄影到開始錄影的合理延遲，以及對齊的搜尋範圍與步距。
CRANK_EVENT_RIGHT_DEG = 17.6
SHUTTER_LATENCY_S = (0.0, 1.5)
_SEARCH_S = (-3.0, 8.0)
_STEP_S = .002


def emg_timebase(t: np.ndarray, clock: np.ndarray | None) -> dict:
    """以穩健線性回歸比對感測器時間與電腦時鐘，求出時間倍率與起始時刻。"""
    fallback = {"source": "file", "scale": 1.0, "wall0": None, "residual_std_s": None}
    if clock is None:
        return fallback
    t = np.asarray(t, float); clock = np.asarray(clock, float)
    ok = np.isfinite(t) & np.isfinite(clock)
    if ok.sum() < 1000:
        return fallback
    tt, cc = t[ok], clock[ok]
    # 同一批封包共用一個時鐘值，只取每批最後一點。
    last = np.r_[cc[1:] != cc[:-1], True]
    tt, cc = tt[last], cc[last]
    if len(cc) < 50 or cc[-1] - cc[0] < 5:
        return fallback
    x, y = tt - t[0], cc - cc[0]
    keep = np.ones(len(x), bool)
    for _ in range(3):
        slope, intercept = np.polyfit(x[keep], y[keep], 1)
        residual = y - (slope * x + intercept)
        mad = np.median(np.abs(residual[keep] - np.median(residual[keep])))
        keep = np.abs(residual) <= max(.005, 4.5 * mad)
    if not .9 <= slope <= 1.1 or np.std(residual[keep]) > .05:
        return fallback
    return {"source": "clock_epoch_s", "scale": float(slope), "wall0": float(cc[0] + intercept),
            "residual_std_s": float(np.std(residual[keep]))}


def _event_fraction(side: str) -> float:
    bdc = 180.0 if side == "R" else 0.0
    return ((CRANK_EVENT_RIGHT_DEG - bdc) % 360) / 360


def _pedal_count_alignment(video: dict, pedal_path: Path, wall0: float) -> dict:
    """以踏板圈數封包對齊影片。

    在搜尋範圍內逐一位移，找出「累計圈數與影片最低點」最一致的時間差，
    並比較相鄰一圈的候選，作為可信度依據。
    """
    pedal = pd.read_csv(pedal_path, encoding="utf-8-sig", usecols=["timestamp", "crank_revolutions"])
    pedal = pedal.apply(pd.to_numeric, errors="coerce").dropna().sort_values("timestamp")
    arrival = pedal.timestamp.to_numpy(float) - wall0
    counts = pedal.crank_revolutions.to_numpy(float)
    bounds = np.asarray(video.get("cycles", []), float) + float(video.get("source_start_s", 0))
    if len(bounds) < 8 or len(arrival) < 10:
        return {}
    fraction = _event_fraction(video.get("side", "R"))
    events = bounds[:, 0] + fraction * (bounds[:, 1] - bounds[:, 0])
    period = float(np.median(bounds[:, 1] - bounds[:, 0]))
    offsets = np.arange(*_SEARCH_S, _STEP_S)
    error = np.full(len(offsets), np.inf)
    used = np.zeros(len(offsets), int)
    for i, offset in enumerate(offsets):
        predicted = events + offset
        inside = (arrival > predicted[0] + .05) & (arrival < predicted[-1] - .05)
        if inside.sum() < 10:
            continue
        step = counts[inside] - np.searchsorted(predicted, arrival[inside])
        error[i] = np.mean(step != np.median(step))
        used[i] = inside.sum()
    if not np.isfinite(error).any():
        return {}
    # 每個候選至少相隔半圈，避免同一個最佳點被重複列出。
    basins = []
    for i in np.argsort(error, kind="stable"):
        if not np.isfinite(error[i]) or len(basins) == 7:
            break
        if all(abs(offsets[i] - b["offset_s"]) > .5 * period for b in basins):
            same = np.flatnonzero((error == error[i]) & (np.abs(offsets - offsets[i]) < .25 * period))
            basins.append({"offset_s": float(offsets[same].mean()), "error": float(error[i]),
                           "packets": int(used[i]),
                           "window_s": float(offsets[same].max() - offsets[same].min() + _STEP_S)})
    # 優先選擇錄影延遲合理的候選；其他候選明顯更吻合（至少少 3 個不符的封包）時才改選。
    lo, hi = SHUTTER_LATENCY_S
    plausible = [b for b in basins if lo - .1 <= b["offset_s"] <= hi + .1]
    chosen = min(plausible or basins, key=lambda b: b["error"])
    best = basins[0]
    if best is not chosen and (best["error"] - chosen["error"]) * best["packets"] <= -3:
        chosen = best
    others = sorted((b for b in basins if b is not chosen), key=lambda b: b["error"])
    margin = (others[0]["error"] - chosen["error"]) * chosen["packets"] if others else 99
    return {**chosen, "fraction": fraction, "period_s": period, "margin_packets": float(margin),
            "within_prior": lo - .1 <= chosen["offset_s"] <= hi + .1,
            "alternatives": sorted({round(chosen["offset_s"] + k * period, 3) for k in (-1, 1)})}


def estimate_emg_anchor(emg_path: Path, video: dict, capture: dict,
                        pedal_path: Path | None = None) -> dict:
    """自動對齊影片與 EMG：先用踏板圈數，其次影片建立時間，都不可用時請使用者手動輸入。"""
    source_start = float(video.get("source_start_s", 0))
    result = {"state": "needs alignment", "anchor_s": None, "method": "manual", "confidence": "none",
              "reason": "請手動輸入 EMG 對齊秒數。", "matched_cycles": 0, "alternatives": []}
    try:
        frame = pd.read_csv(emg_path, encoding="utf-8-sig",
                            usecols=lambda col: col in {"time_seconds", "clock_epoch_s"})
    except (OSError, ValueError):
        return {**result, "reason": "讀不到 EMG CSV。"}
    if "time_seconds" not in frame:
        return {**result, "reason": "EMG CSV 缺少 time_seconds。"}
    timebase = emg_timebase(frame.time_seconds.to_numpy(float),
                            frame.clock_epoch_s.to_numpy(float) if "clock_epoch_s" in frame else None)
    result["timebase"] = timebase
    if timebase["wall0"] is None:
        return {**result, "reason": "EMG 沒有可用的電腦時鐘（clock_epoch_s），請手動輸入對齊秒數。"}
    if pedal_path is not None:
        try:
            match = _pedal_count_alignment(video, pedal_path, timebase["wall0"])
        except (OSError, ValueError, KeyError):
            match = {}
        if match and match["error"] <= .15:
            confident = match["error"] <= .1 and match["margin_packets"] >= 2
            spread = 12 / 360 * match["period_s"]
            uncertainty = float(np.hypot(match["window_s"] / 2 + .02, spread))
            return {"state": "aligned", "anchor_s": match["offset_s"] + source_start,
                    "offset_s": match["offset_s"], "method": "pedal_count", "confidence": "high" if confident else "medium",
                    "reason": (f"以踏板圈數封包對齊（{match['packets']} 個封包、{round(match['error'] * match['packets'])} 個不符）；"
                               f"保留影片 0 秒對應 EMG {match['offset_s'] + source_start:.3f} 秒；"
                               f"模型估計時間不確定度約 ±{uncertainty * 1000:.0f} ms，未經獨立同步訊號驗證。"
                               + ("" if confident else
                                  "相鄰一圈的候選也接近，已依錄影啟動時間自動選定；"
                                  "踩踏角度結果不受影響，只影響圈數編號。")),
                    "uncertainty_s": uncertainty, "matched_cycles": match["packets"],
                    "crank_event_right_deg": CRANK_EVENT_RIGHT_DEG,
                    "alternatives": [round(value + source_start, 3) for value in match["alternatives"]]}
    try:
        creation = float(capture.get("creation_epoch_s"))
    except (TypeError, ValueError):
        creation = float("nan")
    if np.isfinite(creation):
        offset = creation - timebase["wall0"]
        if SHUTTER_LATENCY_S[0] - 5 <= offset <= SHUTTER_LATENCY_S[1] + 5:
            return {**result, "state": "aligned", "anchor_s": offset + source_start, "offset_s": offset,
                    "method": "video_creation_time", "confidence": "low",
                    "reason": "以攝影機建立時間粗略對齊（只到整秒、相機時鐘可能有偏差），建議微調。",
                    "uncertainty_s": 1.0}
    return {**result, "reason": "沒有踏板圈數封包或影片建立時間可用，請手動輸入對齊秒數。"}


def activation_interval(profile: np.ndarray, threshold: float = .2) -> dict:
    """活化區間：高於「最低值 + 20% 振幅」的最長連續角度範圍（可跨越 0°）。"""
    profile = np.asarray(profile, float)
    bins = len(profile)
    if bins == 0 or not np.isfinite(profile).all() or np.ptp(profile) <= 0:
        return {"onset_deg": np.nan, "offset_deg": np.nan, "duty_pct": np.nan}
    active = profile > profile.min() + threshold * np.ptp(profile)
    if active.all():
        return {"onset_deg": 0.0, "offset_deg": 360.0, "duty_pct": 100.0}
    start = int(np.argmin(active))
    rolled = np.roll(active, -start)
    best_len = best_at = run = 0
    for index, flag in enumerate(rolled):
        run = run + 1 if flag else 0
        if run > best_len:
            best_len, best_at = run, index - run + 1
    onset = (start + best_at) % bins
    width = 360 / bins
    return {"onset_deg": float(onset * width), "offset_deg": float(((onset + best_len) % bins) * width or 360.0),
            "duty_pct": float(best_len * 100 / bins)}


def analyze_video_cycle_emg(emg_path: Path, video: dict, anchor_s: float,
                            sides: dict[str, str], bins: int = 24) -> dict:
    """計算每圈、每條肌肉的 RMS、MDF 與各角度活化程度，再比較前後三分之一。

    肌肉角度以同側腳為準，影片追蹤的另一側加 180°；活化程度以該肌肉包絡線第 99 百分位為 100%。
    """
    bounds = np.asarray(video.get("cycles", []), dtype=float)
    if (not np.isfinite(anchor_s) or not 8 <= bins <= 72 or bounds.ndim != 2
            or bounds.shape[1] != 2 or len(bounds) < 2):
        raise ValueError("影片對齊至少需要兩個有效週期。")
    if (not np.isfinite(bounds).all() or np.any(bounds[:, 1] <= bounds[:, 0])
            or np.any(bounds[1:, 0] < bounds[:-1, 1] - .02)):
        raise ValueError("影片週期邊界無效或互相重疊。")
    t, raw, names, fs_file, clock = _emg(Path(emg_path))
    timebase = emg_timebase(t, clock)
    t = (t - t[0]) * timebase["scale"]
    fs = fs_file / timebase["scale"]
    filtered, envelope = _filter(raw, fs)
    centers = (np.arange(bins) + .5) * 360 / bins
    crank = video.get("crank")
    reference_side = video.get("side") or "R"
    rows = []
    refs = {}
    for column, name in enumerate(names):
        side = sides.get(name)
        if side not in {"L", "R"}:
            continue
        reference = float(np.percentile(envelope[:, column], 99))
        if reference <= 0 or not np.isfinite(reference):
            continue
        refs[name] = reference
        muscle = muscle_key(name)
        side_zh = "左" if side == "L" else "右"
        location = side_zh + MUSCLES.get(muscle, "")
        for cycle_id, (clip_a, clip_b) in enumerate(bounds, int(video.get("first_cycle_number") or 2)):
            a, b = float(anchor_s + clip_a), float(anchor_s + clip_b)
            if a < t[0] or b > t[-1] or not .3 <= b - a <= 3:
                continue
            first, last = np.searchsorted(t, [a, b], side="left")
            if last - first < max(64, int(.5 * fs)) or np.max(np.diff(t[first:last])) > .05:
                continue
            segment = filtered[first:last, column]
            env = envelope[first:last, column]
            angles, measured = cycle_angles(t[first:last] - anchor_s, float(clip_a), float(clip_b), crank)
            if side != reference_side:
                angles = (angles + 180) % 360
            bin_id = np.minimum(bins - 1, np.floor(angles / 360 * bins).astype(int))
            if len(np.unique(bin_id)) != bins:
                continue
            profile = np.array([np.mean(env[bin_id == k]) / reference * 100 for k in range(bins)])
            frequency, power = welch(segment, fs, nperseg=min(1024, len(segment)))
            if power.sum() <= 0:
                continue
            mdf = float(frequency[np.searchsorted(np.cumsum(power), power.sum() / 2)])
            weight = np.maximum(profile - profile.min(), 0)
            match = re.match(r"(?:[LR]_)?S(\d+)(?:_[LR])?", name, re.IGNORECASE)
            rms = float(np.sqrt(np.mean(segment ** 2)) * 1000)
            step = max(1, int(round(.02 * fs)))
            trace_deg = np.round(angles[::step], 1) % 360
            trace_pct = np.round(env[::step] / reference * 100, 1)
            rows.append({"channel": name, "channel_label": _side_name(name, side),
                         "slot": f"S{int(match.group(1)):02d}" if match else name,
                         "muscle": muscle, "location_zh": location, "side": side,
                         "side_zh": side_zh, "cycle": cycle_id, "angle_measured": measured,
                         "time_s": (a + b) / 2, "start_s": a, "end_s": b,
                         "rms_mv": rms, "rms_norm_pct": rms / (reference * 1000) * 100,
                         "mdf_hz": mdf, "on_time_pct": float(np.mean(env > .15 * reference) * 100),
                         "mean_percent": float(profile.mean()), "peak_percent": float(profile.max()),
                         "peak_angle_deg": float(centers[np.argmax(profile)]),
                         "activation_center_deg": _angle_mean(centers, weight) if weight.sum() else float(centers[np.argmax(profile)]),
                         "active_fraction": float(np.mean(profile > profile.min() + .2 * np.ptp(profile))),
                         "trace_deg": trace_deg.tolist(), "trace_pct": trace_pct.tolist(),
                         **{f"bin_{k}": float(value) for k, value in enumerate(profile)}})
    if not rows:
        raise ValueError("這個對齊秒數下沒有任何完整影片週期落在 EMG 資料內，請改回自動對齊。")
    cycles = pd.DataFrame(rows)
    low, high = cycles.time_s.min(), cycles.time_s.max()
    # 以時間三等分：前段與後段各取三分之一。
    third = (high - low) / 3
    start, end = (float(low), float(low + third)), (float(high - third), float(high))
    cycles["phase"] = np.select([cycles.time_s <= start[1], cycles.time_s >= end[0]],
                                 ["start", "end"], default="mid")
    profiles, summary = [], []
    for name, channel in cycles.groupby("channel", sort=False):
        early, late = channel[channel.phase == "start"], channel[channel.phase == "end"]
        for phase, subset in (("all", channel), ("start", early), ("end", late)):
            for k, center in enumerate(centers):
                values = subset[f"bin_{k}"]
                profiles.append({"channel": name, "channel_label": channel.channel_label.iloc[0],
                                 "muscle": channel.muscle.iloc[0], "location_zh": channel.location_zh.iloc[0],
                                 "side": channel.side.iloc[0], "side_zh": channel.side_zh.iloc[0],
                                 "phase": phase, "angle_deg": float(center),
                                 "mean_percent": float(values.mean()) if len(values) else np.nan,
                                 "sd_percent": float(values.std()) if len(values) > 1 else np.nan})
        if len(early) < 2 or len(late) < 2:
            continue
        rms_trend = linregress(channel.time_s, channel.rms_mv) if len(channel) > 2 else None
        mdf_trend = linregress(channel.time_s, channel.mdf_hz) if len(channel) > 2 else None
        rms_a, rms_b = early.rms_mv.mean(), late.rms_mv.mean()
        bin_columns = [f"bin_{k}" for k in range(bins)]
        intervals = {}
        for phase, subset in (("all", channel), ("start", early), ("end", late)):
            window = activation_interval(subset[bin_columns].mean().to_numpy(float))
            suffix = "" if phase == "all" else f"_{phase}"
            intervals.update({f"active_onset_deg{suffix}": window["onset_deg"],
                              f"active_offset_deg{suffix}": window["offset_deg"],
                              f"active_duty_pct{suffix}": window["duty_pct"]})
        summary.append({"channel": name, "channel_label": channel.channel_label.iloc[0],
                        "muscle": channel.muscle.iloc[0], "location_zh": channel.location_zh.iloc[0],
                        "side": channel.side.iloc[0], "side_zh": channel.side_zh.iloc[0],
                        "n_start": len(early), "n_end": len(late), "norm_mv": refs[name] * 1000,
                        "rms_mv_start": float(rms_a), "rms_mv_end": float(rms_b),
                        "rms_change_percent": float((rms_b / rms_a - 1) * 100) if rms_a else np.nan,
                        "mean_percent_start": float(early.mean_percent.mean()),
                        "mean_percent_end": float(late.mean_percent.mean()),
                        "peak_percent_start": float(early.peak_percent.mean()),
                        "peak_percent_end": float(late.peak_percent.mean()),
                        "peak_angle_start": _angle_mean(early.peak_angle_deg.to_numpy(float)),
                        "peak_angle_end": _angle_mean(late.peak_angle_deg.to_numpy(float)),
                        "mdf_start": float(early.mdf_hz.mean()), "mdf_end": float(late.mdf_hz.mean()),
                        "mdf_change_hz": float(late.mdf_hz.mean() - early.mdf_hz.mean()),
                        "on_time_pct": float(channel.on_time_pct.mean()),
                        "on_time_pct_start": float(early.on_time_pct.mean()),
                        "on_time_pct_end": float(late.on_time_pct.mean()),
                        "p_mean": float(mannwhitneyu(early.mean_percent, late.mean_percent).pvalue),
                        "p_mdf": float(mannwhitneyu(early.mdf_hz, late.mdf_hz).pvalue),
                        "rms_slope_percent_per_min": float(rms_trend.slope * 60 / channel.rms_mv.mean() * 100)
                        if rms_trend and channel.rms_mv.mean() else np.nan,
                        "rms_slope_p": float(rms_trend.pvalue) if rms_trend else np.nan,
                        "mdf_slope_hz_per_min": float(mdf_trend.slope * 60) if mdf_trend else np.nan,
                        "mdf_slope_p": float(mdf_trend.pvalue) if mdf_trend else np.nan,
                        "start_window_s": [float(early.start_s.min()), float(early.end_s.max())],
                        "end_window_s": [float(late.start_s.min()), float(late.end_s.max())],
                        **intervals})
    return {"cycles": cycles, "profiles": pd.DataFrame(profiles), "summary": pd.DataFrame(summary),
            "settings": {"bins": bins, "start": start, "end": end, "angle_unit": "deg", "version": CYCLE_REPORT_VERSION},
            "sync": {"anchor_s": float(anchor_s), "valid_cycles": int(cycles.cycle.nunique()),
                     "fs_file_hz": float(fs_file), "fs_real_hz": float(fs),
                     "timebase": timebase["source"],
                     "angle_label": "踩踏角度（0° = 該肌肉同側腳的最高點）",
                     "angle_source": "measured" if cycles.angle_measured.mean() >= .5 else "time",
                     "measured_cycle_share": float(cycles.drop_duplicates("cycle").angle_measured.mean()),
                     "crank_bdc_sd_deg": (crank or {}).get("bdc_sd_deg"),
                     "video_reference_side": reference_side}}
