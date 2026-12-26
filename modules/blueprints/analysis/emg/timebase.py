"""EMG 的實際時間軸：資料庫與原始檔保留收集端寫入的時間，讀出來分析或顯示時才換算成實際秒數。"""
from __future__ import annotations

import numpy as np
import pandas as pd

from modules.common import emg_time_scale


def emg_timebase(t: np.ndarray, clock: np.ndarray | None) -> dict:
    """求出檔案時間換成實際秒數的倍率與起始時刻：優先比對電腦時鐘，沒有時鐘才用裝置的實際取樣率。"""
    t = np.asarray(t, float)
    scale = emg_time_scale(1 / np.median(np.diff(t))) if len(t) > 2 else 1.0
    fallback = {"source": "device_rate" if scale != 1 else "file", "scale": scale,
                "wall0": None, "residual_std_s": None}
    if clock is None:
        return fallback
    clock = np.asarray(clock, float)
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
    # 封包抵達才蓋時間，傳輸越快越接近實際取樣時刻，所以起始時刻取最早抵達的那幾批。
    return {"source": "clock_epoch_s", "scale": float(slope),
            "wall0": float(cc[0] + intercept + residual[keep].min()),
            "residual_std_s": float(np.std(residual[keep]))}


def read_timebase(path) -> dict:
    """直接由 EMG CSV 求出時間倍率與起始時刻。"""
    frame = pd.read_csv(path, encoding="utf-8-sig",
                        usecols=lambda column: column in {"time_seconds", "clock_epoch_s"})
    return emg_timebase(frame.time_seconds.to_numpy(float),
                        frame.clock_epoch_s.to_numpy(float) if "clock_epoch_s" in frame else None)
