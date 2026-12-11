"""EMG-only fatigue trend: per-second RMS and median frequency for every channel.

No pedal or video is needed. The filtered 250 ms feature windows (see
``features.extract_features``) are pooled into 1-second units (about one pedal
revolution at 60 rpm). The page then follows the teacher's DataLake method:
RMS is smoothed over 9 units, MDF is averaged in 10-second buckets over the
units where the muscle is active (RMS above its own median), and the fatigue
rate is the regression slope per minute.

Times use the real EMG clock when the CSV carries ``clock_epoch_s`` (the file's
nominal rate is a few percent off), and MDF is rescaled the same way.
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pandas as pd

from modules.blueprints.analysis.emg.features import FeatureSettings, extract_features
from modules.blueprints.analysis.pedal.angle_emg import MUSCLES, _muscle_key
from modules.blueprints.analysis.video.cycle_emg import emg_timebase

UNIT_S = 1.0


def _round(values: np.ndarray, digits: int) -> list:
    return [None if not np.isfinite(value) else round(float(value), digits) for value in values]


def emg_fatigue(emg_path: Path, sides: dict, labels: dict,
                features: dict | None = None) -> dict:
    """Per-second RMS (mV) and MDF (Hz) per channel, labelled with muscle and side."""
    if features is None:
        features = extract_features(emg_path, FeatureSettings())
    frame = pd.read_csv(emg_path, encoding="utf-8-sig",
                        usecols=lambda column: column in {"time_seconds", "clock_epoch_s"})
    t_file = frame.time_seconds.to_numpy(float)
    timebase = emg_timebase(t_file, frame.clock_epoch_s.to_numpy(float) if "clock_epoch_s" in frame else None)
    scale = timebase["scale"]
    t_real = features["t_center"] * scale                    # t_center already starts at the first sample
    unit = np.floor(t_real / UNIT_S).astype(int)
    keys, counts = np.unique(unit, return_counts=True)
    keys = keys[counts >= .5 * counts.max()]                 # drop a short last second
    rms_all = features["series"]["rms_mv"]
    mdf_all = features["series"]["mdf_hz"] / scale           # spectral axis follows the real rate
    masks = [unit == key for key in keys]
    rms_units = np.array([np.sqrt(np.nanmean(rms_all[mask] ** 2, axis=0)) for mask in masks])
    mdf_units = np.array([np.nanmean(mdf_all[mask], axis=0) for mask in masks])
    time_s, channels = (keys + .5) * UNIT_S, []
    for index, column in enumerate(features["channels"]):
        rms, mdf = rms_units[:, index], mdf_units[:, index]
        muscle = _muscle_key(column)
        side = sides.get(column)
        channels.append({
            "channel": column, "muscle": muscle, "side": side if side in {"L", "R"} else None,
            "label": labels.get(column) or (f"{'左' if side == 'L' else '右' if side == 'R' else ''}{MUSCLES.get(muscle, column)}"),
            "rms_mv": _round(rms, 4), "mdf_hz": _round(mdf, 2),
        })
    return {"time_s": _round(time_s, 2), "channels": channels, "unit_s": UNIT_S,
            "timebase": timebase["source"], "fs_real_hz": round(features["fs"] / scale, 2)}
