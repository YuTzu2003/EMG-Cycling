"""Per-cycle (per crank-revolution) pedal + EMG analysis, WITHOUT absolute angle.

The angle analysis needs to know where top-dead-centre is, and pinning that down
is the hard, video-dependent part that keeps getting rejected for accuracy.  A
great deal can still be said about a ride without ever naming a physical pedal
angle, by treating each crank revolution as one cycle and measuring:

    * per-cycle EMG amplitude (RMS) and spectral fatigue (median frequency),
    * cadence and cycle-to-cycle timing,
    * the pedal's own power / cadence / left-right balance per cycle,
    * the *shape* of each muscle's activation across the cycle, expressed as a
      percentage of the cycle measured FROM THE CRANK-COUNT EVENT.

That percentage is an internally consistent reference, not an anatomical angle:
the crank counter ticks at a fixed but unknown physical position, so 0 % here is
"the moment the revolution counter advanced", never top-dead-centre.  This module
therefore needs no video, no YOLO, no TDC calibration and no literature template.

It still needs the EMG and pedal clocks aligned in time (scale + offset); that is
reused from the angle pipeline's rhythm/shared-clock fit, which does not depend on
absolute angle.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
from scipy.signal import welch
from scipy.stats import linregress

from modules.blueprints.analysis.pedal.angle_emg import (
    MUSCLES, _angles, _emg, _events, _filter, _fit_clock, _muscle_key,
    _shared_clock, _side_name)
from modules.blueprints.analysis.pedal.csv_import import load_pedal_csv

MV_PER_VOLT = 1000.0


@dataclass(frozen=True)
class CycleSettings:
    bins: int = 20                         # relative-cycle bins (each = 5 % of a revolution)
    percentile: float = 99.0               # per-channel normalization (% of session peak)
    min_cycle_s: float = 0.30              # reject implausibly short/long revolutions
    max_cycle_s: float = 3.0
    min_mdf_cycle_s: float = 0.40          # below this a single revolution is too short for a stable spectrum
    min_coverage: float = 0.5              # EMG sample coverage within a cycle to trust it
    scale: float | None = None             # manual EMG clock ratio (overrides the fit)
    offset_s: float | None = None          # manual EMG->pedal time offset

    def validate(self) -> None:
        if not 8 <= self.bins <= 72 or not 50 <= self.percentile < 100:
            raise ValueError("逐圈分析的分箱或正規化百分位設定不正確。")
        if self.scale is not None and not 0.8 <= self.scale <= 1.2:
            raise ValueError("EMG 時間比例須介於 0.8 和 1.2。")


def _resolve_clock(t, envelope, events, fs, emg_clock, pedal_path, settings):
    """Map EMG sample time -> pedal-session time as session_t = (t - intercept) / scale.

    Reuses the angle pipeline's clock logic, but NOT its expected-angle template
    (which only exists to pin absolute phase).  Order: manual, rhythm fit, shared
    wall clock.  Returns (session_t, meta)."""
    if settings.scale is not None:
        scale = settings.scale
        offset = settings.offset_s or 0.0
        return t / scale + offset, {"state": "手動時間比例", "scale": float(scale)}
    estimated, candidates = _fit_clock(t, envelope, events, fs)
    if estimated is not None and candidates and "intercept" in candidates[0]:
        scale = float(estimated)
        intercept = float(candidates[0]["intercept"])
        return (t - intercept) / scale, {"state": "自動校正（節奏對齊）", "scale": scale,
                                          "correlation": candidates[0].get("correlation"),
                                          "residual_std_s": candidates[0].get("residual_std_s")}
    shared = _shared_clock(emg_clock, t, pedal_path)
    if shared is not None:
        scale = shared["scale"]
        return t / scale + shared["offset_s"], {"state": "自動校正（共用時鐘）", "scale": float(scale),
                                                 "residual_std_s": shared["residual_std_s"]}
    raise ValueError("無法可靠對齊 EMG 與踏板時間。請檢查同步，或輸入已量測的時間比例。")


def _pedal_per_cycle(pedal_path: Path, starts: np.ndarray, ends: np.ndarray) -> list[dict]:
    """Average the pedal packets that fall inside each cycle's time window."""
    try:
        records = load_pedal_csv(pedal_path)
    except (ValueError, OSError):
        records = []
    times = np.array([r["session_seconds"] for r in records], dtype=float) if records else np.empty(0)
    fields = ("power_w", "cadence_rpm", "left_balance_percent", "left_power_w", "right_power_w")
    rows = []
    for index, (lo, hi) in enumerate(zip(starts, ends)):
        inside = [records[i] for i in np.flatnonzero((times >= lo) & (times < hi))] if len(times) else []
        row = {"cycle": index, "n_pedal": len(inside)}
        for field in fields:
            values = [v for r in inside if (v := r.get(field)) is not None and np.isfinite(v)]
            row[field] = float(np.mean(values)) if values else None
        rows.append(row)
    return rows


def analyze_cycle_emg(emg_path: Path, pedal_path: Path, sides: dict[str, str],
                      settings: CycleSettings = CycleSettings()) -> dict:
    """Per-cycle pedal + EMG analysis anchored to crank events (no absolute angle).

    Returns dataframes (``cycles`` one row per cycle×channel, ``pedal`` one row
    per cycle, ``profiles`` the ensemble activation shape, ``summary`` per
    channel) plus ``sync`` metadata."""
    settings.validate()
    t, raw, names, fs, emg_clock = _emg(emg_path)
    angle, _calibrated = _angles(pedal_path)
    filtered, envelope = _filter(raw, fs)
    events = _events(angle)
    if len(events) < 6:
        raise ValueError("有效踏板圈數不足。")

    session_t, sync = _resolve_clock(t, envelope, events, fs, emg_clock, pedal_path, settings)
    sync["fs_file_hz"] = float(fs)
    sync["fs_corrected_hz"] = float(fs * sync["scale"])

    events = np.asarray(events, dtype=float)
    starts, ends = events[:-1], events[1:]
    durations = ends - starts
    plausible = (durations >= settings.min_cycle_s) & (durations <= settings.max_cycle_s)

    # Assign every EMG sample to the cycle whose [start, end) window contains it.
    index_of = np.searchsorted(events, session_t, side="right") - 1
    in_range = (index_of >= 0) & (index_of < len(starts))
    cycle_id = np.where(in_range, index_of, -1)
    good_cycle = np.zeros(len(session_t), dtype=bool)
    good_cycle[in_range] = plausible[index_of[in_range]]
    cycle_percent = np.full(len(session_t), np.nan)
    sel = good_cycle
    cycle_percent[sel] = (session_t[sel] - starts[cycle_id[sel]]) / durations[cycle_id[sel]] * 100.0

    centers = (np.arange(settings.bins) + 0.5) * 100.0 / settings.bins
    bin_columns = [f"bin_{k}" for k in range(settings.bins)]

    rows = []
    channel_meta = {}
    for index, name in enumerate(names):
        muscle = _muscle_key(name)
        side = sides.get(name)
        side_zh = "左" if side == "L" else "右" if side == "R" else ""
        location_zh = (side_zh + MUSCLES[muscle]) if muscle else (side_zh or name)
        channel_meta[name] = {"channel": name, "channel_label": _side_name(name, side),
                              "side": side, "location_zh": location_zh}
        column_env = envelope[:, index]
        reference = float(np.percentile(column_env[good_cycle], settings.percentile)) if good_cycle.any() else 0.0
        if not np.isfinite(reference) or reference <= 0:
            continue
        normalized = column_env / reference * 100.0
        for cid in range(len(starts)):
            if not plausible[cid]:
                continue
            mask = good_cycle & (cycle_id == cid)
            n = int(mask.sum())
            coverage = n / max(durations[cid] * fs, 1.0)
            # Sample-sufficiency gate relaxed per request: keep any plausible cycle
            # with at least one EMG sample (coverage is still computed and reported,
            # just no longer used to reject cycles). RMS needs ≥1 sample; MDF keeps
            # its own stricter n≥64 gate below.
            if n < 1:
                continue
            segment = filtered[mask, index]
            rms_mv = float(np.sqrt(np.mean(segment ** 2)) * MV_PER_VOLT)
            mdf = None
            if durations[cid] >= settings.min_mdf_cycle_s and n >= 64:
                frequency, power = welch(segment, fs, nperseg=min(256, n))
                total = power.sum()
                if total > 0:
                    mdf = float(frequency[np.searchsorted(np.cumsum(power), total / 2)])
            percent = cycle_percent[mask]
            bin_id = np.clip((percent / (100.0 / settings.bins)).astype(int), 0, settings.bins - 1)
            profile = np.array([np.mean(normalized[mask][bin_id == k]) if np.any(bin_id == k) else np.nan
                                for k in range(settings.bins)])
            peak_bin = float(centers[int(np.nanargmax(profile))]) if np.isfinite(profile).any() else np.nan
            finite_profile = profile[np.isfinite(profile)]
            duty = (float(np.mean(finite_profile > (finite_profile.min() + 0.2 * np.ptp(finite_profile))))
                    if finite_profile.size and np.ptp(finite_profile) > 0 else np.nan)
            rows.append({"channel": name, **{k: channel_meta[name][k] for k in ("channel_label", "side", "location_zh")},
                         "cycle": cid, "time_s": float(np.mean(session_t[mask])),
                         "rms_mv": rms_mv, "mdf_hz": mdf, "coverage": float(coverage),
                         "peak_bin_percent": peak_bin, "duty_fraction": duty,
                         **{bin_columns[k]: profile[k] for k in range(settings.bins)}})
    if not rows:
        raise ValueError("沒有完整且有效的踩踏圈；請檢查踏板缺漏、同步與感測器側別。")
    cycles = pd.DataFrame(rows)

    pedal = pd.DataFrame(_pedal_per_cycle(pedal_path, starts, ends))
    pedal["start_s"] = starts
    pedal["end_s"] = ends
    pedal["duration_s"] = durations
    pedal["cadence_event_rpm"] = np.where(plausible, 60.0 / durations, np.nan)
    pedal["plausible"] = plausible

    # Start / end comparison blocks: first and last third of the analysed cycles,
    # by time, matching the EMG-feature and angle analyses.
    valid_cycle_ids = sorted(cycles.cycle.unique())
    t_lo = float(cycles.time_s.min())
    t_hi = float(cycles.time_s.max())
    third = (t_hi - t_lo) / 3.0
    start_block = (t_lo, t_lo + third)
    end_block = (t_hi - third, t_hi)

    profiles, summary = [], []
    for name in cycles.channel.unique():
        channel = cycles[cycles.channel == name]
        start = channel[channel.time_s.between(*start_block)]
        end = channel[channel.time_s.between(*end_block)]
        for phase, subset in (("all", channel), ("start", start), ("end", end)):
            for k, center in enumerate(centers):
                values = subset[bin_columns[k]].dropna()
                profiles.append({"channel": name, "channel_label": channel.channel_label.iloc[0],
                                 "location_zh": channel.location_zh.iloc[0], "side": channel.side.iloc[0],
                                 "phase": phase, "bin_center_percent": center,
                                 "mean_percent": float(values.mean()) if len(values) else np.nan,
                                 "sd_percent": float(values.std()) if len(values) > 1 else np.nan})
        rms_trend = linregress(channel.time_s, channel.rms_mv) if len(channel) > 2 else None
        mdf_series = channel.dropna(subset=["mdf_hz"])
        mdf_trend = linregress(mdf_series.time_s, mdf_series.mdf_hz) if len(mdf_series) > 2 else None
        rms_start = float(start.rms_mv.mean()) if len(start) else None
        rms_end = float(end.rms_mv.mean()) if len(end) else None
        mdf_start = float(start.mdf_hz.mean()) if start.mdf_hz.notna().any() else None
        mdf_end = float(end.mdf_hz.mean()) if end.mdf_hz.notna().any() else None
        summary.append({"channel": name, "channel_label": channel.channel_label.iloc[0],
                        "location_zh": channel.location_zh.iloc[0], "side": channel.side.iloc[0],
                        "n_cycles": int(len(channel)), "n_start": int(len(start)), "n_end": int(len(end)),
                        "rms_start": rms_start, "rms_end": rms_end,
                        "rms_change_percent": ((rms_end / rms_start - 1) * 100
                                               if rms_start and rms_end else None),
                        "rms_slope_per_min": (rms_trend.slope * 60 / channel.rms_mv.mean() * 100
                                              if rms_trend and channel.rms_mv.mean() else None),
                        "mdf_start": mdf_start, "mdf_end": mdf_end,
                        "mdf_change_hz": (mdf_end - mdf_start if mdf_start and mdf_end else None),
                        "mdf_slope_hz_per_min": mdf_trend.slope * 60 if mdf_trend else None})

    sync["valid_cycles"] = int(len(valid_cycle_ids))
    sync["total_cycles"] = int(len(starts))
    sync["plausible_cycles"] = int(plausible.sum())
    sync["median_cadence_rpm"] = float(np.nanmedian(pedal.cadence_event_rpm)) if plausible.any() else None
    cadence_valid = pedal.loc[plausible, "cadence_event_rpm"].dropna()
    sync["cadence_cov_percent"] = (float(cadence_valid.std() / cadence_valid.mean() * 100)
                                   if len(cadence_valid) > 2 and cadence_valid.mean() else None)
    return {"cycles": cycles, "pedal": pedal, "profiles": pd.DataFrame(profiles),
            "summary": pd.DataFrame(summary), "sync": sync, "settings": {"bins": settings.bins},
            "blocks": {"start": start_block, "end": end_block}}
