"""身體穩定度：把頭、肩、髖、膝的移動拆成隨踩踏重複、緩慢位移與逐圈不一致三部分。

隨踩踏重複的移動以每 10° 平均；緩慢位移為 5 秒移動平均；兩者以外的就是逐圈散佈，越小越穩定。
"""
from __future__ import annotations

import math

import numpy as np

from .people import ANKLE, HIP, KNEE, NOSE, SHOULDER, Clip, is_side_view, joint

BINS = 36
SMOOTH = 5             # 中位數濾波的格數，去除單格的偵測跳動
SERIES_POINTS = 1500   # 時間曲線最多存幾點
_MIN_VISIBLE = .8      # 某部位至少要在幾成的格數看得到
NAMES = {
    "side": {"head_x": "頭部前後", "head_y": "頭部上下", "shoulder_x": "肩部前後", "shoulder_y": "肩部上下",
             "hip_x": "髖部前後", "hip_y": "髖部上下", "trunk_lean": "軀幹傾角"},
    "front": {"head": "頭部左右", "shoulders": "肩部左右", "hips": "髖部左右", "trunk_lean": "軀幹側傾",
              "shoulder_tilt": "肩線傾斜", "knee_right": "右膝左右", "knee_left": "左膝左右"},
}


def turn_ranges(times: np.ndarray, values: np.ndarray, degrees: np.ndarray) -> list[tuple[float, float]]:
    """每一圈的（中間時間, 移動範圍）；只算完整的圈，開頭與結尾只騎一部分的圈範圍會偏小。"""
    turns = np.floor(degrees / 360)
    enough = .3 / float(np.median(np.diff(times)))
    found = []
    for turn in np.unique(turns):
        inside = turns == turn
        if inside.sum() >= enough and np.ptp(degrees[inside]) >= 270:
            found.append((float(times[inside].mean()), float(np.ptp(values[inside]))))
    return found


def _split(times: np.ndarray, values: np.ndarray, degrees: np.ndarray, riding: np.ndarray) -> dict | None:
    """一個部位的穩定度數值；degrees 為該部位對應腳的連續踩踏角度。"""
    valid = riding & np.isfinite(values)
    if valid.sum() < max(100, _MIN_VISIBLE * riding.sum()):
        return None
    frames = np.arange(len(values))
    values = values - values[valid].mean()
    filled = np.interp(frames, frames[valid], values[valid])
    half = max(1, round(2.5 / float(np.median(np.diff(times)))))
    total = np.r_[0, np.cumsum(filled)]
    first, last = np.maximum(frames - half, 0), np.minimum(frames + half + 1, len(filled))
    slow = (total[last] - total[first]) / (last - first)
    fast = filled - slow
    bins = np.minimum((degrees[valid] % 360 // (360 / BINS)).astype(int), BINS - 1)
    counts = np.bincount(bins, minlength=BINS)
    if counts.min() == 0:
        return None
    cycle = np.bincount(bins, fast[valid], minlength=BINS) / counts
    centres = (np.arange(BINS) + .5) * 360 / BINS
    scatter = fast[valid] - np.interp(degrees[valid] % 360, centres, cycle, period=360)
    ranges = [size for _time, size in turn_ranges(times[valid], filled[valid], degrees[valid])]
    return {"cycle": cycle, "cycle_amp": float(np.ptp(cycle)), "slow_range": float(np.ptp(slow[valid])),
            "scatter_sd": float(scatter.std()), "turn_range_median": float(np.median(ranges)) if ranges else None,
            "turn_range_cv": float(np.std(ranges) / np.mean(ranges)) if ranges and np.mean(ranges) > 0 else None}


def riding_frames(times: np.ndarray, right_deg: np.ndarray) -> np.ndarray:
    """穩定踩踏的格：踏頻高於中位數的六成，並略過起步的第一圈。"""
    known = np.isfinite(right_deg)
    riding = np.zeros(len(times), bool)
    if known.sum() < 100:
        return riding
    speed = np.gradient(right_deg[known], times[known])
    moving = speed > 30
    if moving.sum() < 100:
        return riding
    riding[known] = (speed > .6 * np.median(speed[moving])) & (right_deg[known] > right_deg[known][moving][0] + 360)
    return riding


def _measure(clip: Clip, signals: dict[str, tuple[str, np.ndarray, float]], right_deg: np.ndarray) -> dict:
    """signals：代號 → （單位, 每格數值, 對應腳比右腳多幾度）。"""
    riding = riding_frames(clip.times, right_deg)
    rows, series = [], {}
    step = math.ceil(len(clip.times) / SERIES_POINTS)
    for key, (unit, values, phase) in signals.items():
        measured = _split(clip.times, values, right_deg + phase, riding) if riding.any() else None
        if measured:
            rows.append({"key": key, "unit": unit, **measured})
            centred = values - np.nanmean(values[riding])
            series[key] = np.column_stack([clip.times, centred])[::step]
    if not rows:
        raise ValueError("影片中騎乘者的身體沒有完整入鏡，無法計算穩定度。")
    return {"signals": rows, "series": series}


def measure_side(clip: Clip, rider: np.ndarray, side: str, right_deg: np.ndarray) -> dict:
    """側面：靠近鏡頭那一側的肩、髖與頭部的前後（向前為正）與上下（向上為正）移動。"""
    forward = 1 if side == "R" else -1
    head, shoulder, hip = (joint(rider, index, SMOOTH) - clip.camera for index in (NOSE, SHOULDER[side], HIP[side]))
    trunk = float(np.nanmedian(np.linalg.norm(shoulder - hip, axis=1)))
    if not np.isfinite(trunk) or trunk <= 0:
        raise ValueError("側面影片沒有拍到騎乘者的肩部與髖部，無法計算穩定度。")
    percent = 100 / trunk
    signals = {}
    for name, place in (("head", head), ("shoulder", shoulder), ("hip", hip)):
        signals[f"{name}_x"] = "%", forward * place[:, 0] * percent, 0
        signals[f"{name}_y"] = "%", -place[:, 1] * percent, 0
    lean = np.degrees(np.arctan2(forward * (shoulder[:, 0] - hip[:, 0]), hip[:, 1] - shoulder[:, 1]))
    signals["trunk_lean"] = "deg", lean, 0
    return _measure(clip, signals, right_deg)


def _follows_crank(person: np.ndarray, right_deg: np.ndarray) -> float:
    """左右膝的高低差有多少比例隨踩踏角度變化（0–1）；只有騎乘者的膝蓋會跟著曲柄起伏。"""
    difference = joint(person, KNEE["R"])[:, 1] - joint(person, KNEE["L"])[:, 1]
    known = np.isfinite(difference) & np.isfinite(right_deg)
    if known.sum() < 100:
        return 0.0
    difference, angle = difference[known] - difference[known].mean(), np.radians(right_deg[known])
    basis = np.column_stack([np.cos(angle), np.sin(angle), np.ones(len(angle))])
    rest = difference - basis @ np.linalg.lstsq(basis, difference, rcond=None)[0]
    return float(1 - (rest ** 2).sum() / max((difference ** 2).sum(), 1e-9))


def find_front_rider(clip: Clip, right_deg: np.ndarray) -> np.ndarray | None:
    scores = [(_follows_crank(person, right_deg), index) for index, person in enumerate(clip.people)
              if not is_side_view(person)]
    score, index = max(scores, default=(0, 0))
    return clip.people[index] if score >= .2 else None


def measure_front(clip: Clip, rider: np.ndarray, right_deg: np.ndarray) -> dict:
    """正面：左右移動以肩寬的百分比表示，正值為騎乘者右側；膝部正值為向外。"""
    places = {name: {leg: joint(rider, index[leg], SMOOTH) - clip.camera for leg in "LR"}
              for name, index in (("shoulder", SHOULDER), ("hip", HIP), ("knee", KNEE))}
    head = joint(rider, NOSE, SMOOTH) - clip.camera
    shoulders, hips = ((places[name]["L"] + places[name]["R"]) / 2 for name in ("shoulder", "hip"))
    across = places["shoulder"]["L"] - places["shoulder"]["R"]
    width = float(np.nanmedian(np.linalg.norm(across, axis=1)))
    if not np.isfinite(width) or width <= 0:
        raise ValueError("正面影片沒有拍到騎乘者的雙肩，無法計算穩定度。")
    percent = 100 / width
    # 騎乘者的右側在畫面左邊，所以左右方向要反過來
    return _measure(clip, {
        "head": ("%", -head[:, 0] * percent, 0),
        "shoulders": ("%", -shoulders[:, 0] * percent, 0),
        "hips": ("%", -hips[:, 0] * percent, 0),
        "trunk_lean": ("deg", -np.degrees(np.arctan2(shoulders[:, 0] - hips[:, 0], hips[:, 1] - shoulders[:, 1])), 0),
        "shoulder_tilt": ("deg", -np.degrees(np.arctan2(across[:, 1], np.abs(across[:, 0]))), 0),
        "knee_right": ("%", -(places["knee"]["R"][:, 0] - hips[:, 0]) * percent, 0),
        "knee_left": ("%", (places["knee"]["L"][:, 0] - hips[:, 0]) * percent, 180),
    }, right_deg)


def front_picture(path, clip: Clip, rider: np.ndarray) -> str | None:
    """正面影片中間一格的辨識畫面（data URL），用來確認抓到的是騎乘者。"""
    import base64

    import cv2
    seen = np.flatnonzero((rider[:, [*SHOULDER.values(), *HIP.values(), *KNEE.values()], 2] >= .5).all(axis=1))
    if not len(seen):
        return None
    index = seen[len(seen) // 2]
    capture = cv2.VideoCapture(str(path))
    try:
        capture.set(cv2.CAP_PROP_POS_MSEC, clip.times[index] * 1000)
        ok, frame = capture.read()
    finally:
        capture.release()
    if not ok:
        return None
    lines = [(SHOULDER["L"], SHOULDER["R"]), (HIP["L"], HIP["R"])]
    for leg in "LR":
        lines += [(SHOULDER[leg], HIP[leg]), (HIP[leg], KNEE[leg]), (KNEE[leg], ANKLE[leg])]
    size, point = max(2, clip.height // 240), rider[index]
    for start, end in lines:
        if min(point[start, 2], point[end, 2]) >= .5:
            cv2.line(frame, *(tuple(int(value) for value in point[item, :2]) for item in (start, end)),
                     (90, 230, 120), size, cv2.LINE_AA)
    small = cv2.resize(frame, (640, round(frame.shape[0] * 640 / frame.shape[1])), interpolation=cv2.INTER_AREA)
    ok, encoded = cv2.imencode(".jpg", small, [cv2.IMWRITE_JPEG_QUALITY, 80])
    return "data:image/jpeg;base64," + base64.b64encode(encoded).decode() if ok else None
