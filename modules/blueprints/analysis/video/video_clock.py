"""影片在測試時間軸上的位置：影片第 0 秒是錄製開始後的第幾秒。

三種裝置沒有共同的同步訊號，可用的線索是：
- 起步：影片的曲柄與訓練台的飛輪都從靜止開始轉。兩邊累積轉動量相同的時刻，差的就是影片起點加上訓練台的回報延遲。
- 攝影機平常的開始時間：錄製程式開始後，攝影機約 0.95 秒後才開始錄，各次相差不大。
踏板的累計圈數不使用：它標記一圈的曲柄位置每次測試不同，無法決定踩踏角度。
兩台攝影機之間則以錄到的聲音對齊。
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pandas as pd

from modules.services.video_transcode import find_ffmpeg

# 前兩個值以拍到起步的測試校正：比較第一次用力的肌電時刻、影片曲柄開始轉動與訓練台回報的時刻。
CAMERA_START_S = 0.95      # 錄製程式開始後多久攝影機才開始錄影
TRAINER_DELAY_S = 0.3      # 訓練台回報的轉動比實際曲柄晚多少（含平滑與藍牙傳輸）
EMG_FIRST_SAMPLE_S = 0.1   # EMG 第一個樣本比錄製開始晚多少；檔案有電腦時鐘時改用實測值
AGREEMENT_S = 0.6          # 起步結果與平常的開始時間相差在此範圍內才視為一致
_FULL_SPEED_S = 10.0       # 起步階段的長度；之後的資料只用來求轉速與車速的比例
_SOUND_HZ = 8000
_MAX_CAMERA_LAG_S = 15


def read_trainer(path: Path | None) -> tuple[np.ndarray, np.ndarray] | None:
    """訓練台每次更新的時間與車速；重複回報的舊值不算新資料。"""
    if path is None:
        return None
    try:
        table = pd.read_csv(path, encoding="utf-8-sig", usecols=["time_seconds", "speed_kph"])
    except (OSError, ValueError):
        return None
    table = table.apply(pd.to_numeric, errors="coerce").dropna().sort_values("time_seconds")
    times, speed = table.time_seconds.to_numpy(float), table.speed_kph.to_numpy(float)
    updated = np.r_[True, np.diff(speed) != 0]
    return (times[updated], speed[updated]) if updated.sum() >= 20 else None


def _trainer_distance(times: np.ndarray, speed: np.ndarray, grid: np.ndarray) -> np.ndarray:
    """累積轉動量（車速對時間的積分）；從靜止起步時，補上第一筆非零車速之前的加速段。"""
    moving = int(np.flatnonzero(speed > 0)[0])
    if moving:
        following = min(moving + 1, len(speed) - 1)
        rise = speed[moving] / max(speed[following] - speed[moving], .3) * (times[following] - times[moving])
        start = times[moving] - min(.27, rise)
        times, speed = np.r_[0, start, times[moving:]], np.r_[0, 0, speed[moving:]]
    return np.r_[0, np.cumsum(np.interp(grid, times, speed))[:-1]] * (grid[1] - grid[0])


def _ride_start_lag(t: np.ndarray, turns: np.ndarray, grid: np.ndarray, distance: np.ndarray,
                    ratio: float) -> float | None:
    """起步階段訓練台比影片晚多少秒達到相同的累積圈數；影片開始時已在踩踏就無法判斷。"""
    ahead = np.minimum.accumulate(turns[::-1])[::-1]  # 起步前的來回晃動不算前進
    travelled = turns - ahead[0]
    begun = t[np.flatnonzero(ahead <= ahead[0] + 3 / 360)[-1]]
    if begun < t[0] + .2:
        return None
    window = (travelled > 25 / 360) & (t > begun) & (t < begun + _FULL_SPEED_S + 2)
    if window.sum() < 50:
        return None
    lag = np.interp(travelled[window], distance * ratio, grid) - t[window]
    return float(np.median(lag)) if np.std(lag) <= .5 else None


def place_video(t: np.ndarray, turns: np.ndarray, trainer: tuple[np.ndarray, np.ndarray] | None) -> dict:
    """回傳影片第 0 秒在測試時間軸上的位置。t 為影片秒數，turns 為累積圈數（可含起步前的靜止）。"""
    usual = {"video_start_s": CAMERA_START_S, "method": "camera_start", "confidence": "low", "uncertainty_s": .3}
    t, turns = np.asarray(t, float), np.asarray(turns, float)
    if trainer is None or len(t) < 100 or not np.any(trainer[1] > 0):
        return usual
    times, speed = trainer
    grid = np.arange(0, times[-1], .01)
    distance = _trainer_distance(times, speed, grid)
    steady = (t > min(_FULL_SPEED_S, t[0] + (t[-1] - t[0]) / 3)) & (t < times[-1] - 4)
    if steady.sum() < 100:
        return usual

    def mismatch(lag: float) -> tuple[float, float]:
        x = np.interp(t[steady] + lag, grid, distance)
        ratio, offset = np.polyfit(x, turns[steady], 1)
        return float(np.std(turns[steady] - ratio * x - offset)), float(ratio)

    expected = CAMERA_START_S + TRAINER_DELAY_S
    at_usual, ratio = mismatch(expected)
    if speed[0] == 0 and ratio > 0:
        lag = _ride_start_lag(t, turns, grid, distance, ratio)
        if lag is not None:
            start = lag - TRAINER_DELAY_S
            if abs(start - CAMERA_START_S) <= AGREEMENT_S:
                return {"video_start_s": (start + CAMERA_START_S) / 2, "ride_start_s": start,
                        "method": "ride_start", "confidence": "medium", "uncertainty_s": .2}
            return {"video_start_s": start, "ride_start_s": start, "method": "ride_start",
                    "confidence": "low", "uncertainty_s": .4}
    # 沒有拍到起步時，至少確認平常的開始時間與踏頻變化不矛盾；影片可能是另外手動錄的。
    best = min(mismatch(lag)[0] for lag in np.arange(-5, 8, .1))
    return usual if at_usual <= 1.5 * best + .01 else {**usual, "video_start_s": None, "confidence": "none"}


def emg_first_sample(wall0: float | None, pedal_path: Path | None) -> float:
    """EMG 第 0 秒在測試時間軸上的位置；需要 EMG 的電腦時鐘與踏板檔的兩種時間。"""
    if wall0 is None or pedal_path is None:
        return EMG_FIRST_SAMPLE_S
    try:
        pedal = pd.read_csv(pedal_path, encoding="utf-8-sig", usecols=["timestamp", "session_seconds"])
    except (OSError, ValueError):
        return EMG_FIRST_SAMPLE_S
    pedal = pedal.apply(pd.to_numeric, errors="coerce").dropna()
    delay = wall0 - float((pedal.timestamp - pedal.session_seconds).median()) if len(pedal) else np.nan
    return float(delay) if 0 <= delay <= 1 else EMG_FIRST_SAMPLE_S


def _sound(path: Path) -> np.ndarray:
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return np.zeros(0)
    done = subprocess.run([ffmpeg, "-v", "error", "-nostdin", "-i", str(path), "-vn", "-ac", "1", "-ar", str(_SOUND_HZ),
                           "-f", "s16le", "-"], capture_output=True)
    return np.frombuffer(done.stdout, dtype=np.int16).astype(np.float32)


def _sound_shift(first: np.ndarray, second: np.ndarray) -> tuple[float, float]:
    """兩段聲音最吻合的時間差（秒）與明顯程度；只比對相位，不受音量影響（GCC-PHAT）。"""
    size = 1 << int(np.ceil(np.log2(len(first) + len(second))))
    cross = np.fft.rfft(first, size) * np.conj(np.fft.rfft(second, size))
    match = np.fft.irfft(cross / (np.abs(cross) + 1e-9), size)
    limit = _MAX_CAMERA_LAG_S * _SOUND_HZ
    match = np.r_[match[-limit:], match[:limit + 1]]
    best = int(np.argmax(match))
    return (best - limit) / _SOUND_HZ, float(match[best] / (match.std() + 1e-12))


def camera_lag(first: Path, second: Path) -> float | None:
    """第二台攝影機比第一台晚幾秒開始錄；每 20 秒各算一次，多數不一致時視為無法判斷。"""
    a, b = _sound(first), _sound(second)
    length, piece = min(len(a), len(b)), 20 * _SOUND_HZ
    if length <= piece:
        return None
    lag, clarity = _sound_shift(a[:length], b[:length])
    pieces = [_sound_shift(a[start:start + piece], b[start:start + piece])[0] for start in range(0, length - piece, piece)]
    agreeing = sum(abs(value - lag) < .05 for value in pieces)
    return round(lag, 4) if clarity > 8 and agreeing >= .6 * len(pieces) else None
