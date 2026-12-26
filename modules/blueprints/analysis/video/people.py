"""YOLO 姿勢偵測與自動抓人：逐格找出畫面中的每個人，再由腳踝是否持續繞圈挑出騎乘者。"""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

YOLO_MODEL = Path(__file__).resolve().parents[4] / "yolo26n-pose.pt"
# COCO 17 點中用到的關節；R／L 為騎乘者自己的左右。
NOSE = 0
SHOULDER, HIP = {"L": 5, "R": 6}, {"L": 11, "R": 12}
KNEE, ANKLE = {"L": 13, "R": 14}, {"L": 15, "R": 16}

SAMPLE_FPS = 25        # 每秒約分析幾格
MAX_SAMPLES = 9000
MIN_CONFIDENCE = .5
_BATCH = 16
_CAMERA_WIDTH = 640    # 量測鏡頭晃動時的畫面寬度


@dataclass
class Clip:
    """一支影片的偵測結果；people 的每一項是同一個人在每格的 17 點（x、y、信心），沒偵測到的格為 NaN。"""
    times: np.ndarray
    width: int
    height: int
    people: list[np.ndarray]
    camera: np.ndarray      # 每格相對第一格的鏡頭位移（像素）
    device: str


def detect(path: Path, progress=lambda fraction: None) -> Clip:
    """偵測每格的所有人；有 GPU 時自動使用。"""
    import cv2
    import torch
    from ultralytics import YOLO

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise ValueError("無法讀取影片。")
    try:
        fps, frames = capture.get(cv2.CAP_PROP_FPS), int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
        width, height = (int(capture.get(key)) for key in (cv2.CAP_PROP_FRAME_WIDTH, cv2.CAP_PROP_FRAME_HEIGHT))
        if not math.isfinite(fps) or fps <= 0 or frames <= 0:
            raise ValueError("影片缺少有效的影格率或長度。")
        use_gpu = torch.cuda.is_available()
        detector = YOLO(str(YOLO_MODEL) if YOLO_MODEL.is_file() else YOLO_MODEL.name)
        step = max(1, math.ceil(frames / MAX_SAMPLES), round(fps / SAMPLE_FPS))
        times, found, camera, batch = [], [], _Camera(), []

        def analyse() -> None:
            for frame, result in zip(batch, detector.predict(batch, verbose=False, imgsz=640, conf=.3,
                                                             device=0 if use_gpu else "cpu")):
                points = np.zeros((0, 17, 3))
                if result.keypoints is not None and result.boxes is not None and len(result.boxes):
                    points = np.dstack([result.keypoints.xy.cpu().numpy(), result.keypoints.conf.cpu().numpy()])
                found.append(points)
                camera.add(frame, result.boxes.xyxy.cpu().numpy() if len(points) else np.zeros((0, 4)))
            batch.clear()
            progress(min(1, len(found) * step / frames))

        for index in range(frames):
            if not capture.grab():
                break
            if index % step:
                continue
            ok, frame = capture.retrieve()
            if not ok:
                break
            times.append(index / fps)
            batch.append(frame)
            if len(batch) == _BATCH:
                analyse()
        if batch:
            analyse()
    finally:
        capture.release()
    return Clip(np.array(times), width, height, _follow(found), np.array(camera.shifts).reshape(-1, 2),
                f"GPU: {torch.cuda.get_device_name(0)}" if use_gpu else "CPU")


class _Camera:
    """以人以外的背景特徵點量測鏡頭晃動；手持或防手震的鏡頭會讓所有人一起移動。"""

    def __init__(self) -> None:
        self.shifts, self._first, self._points = [], None, None

    def add(self, frame: np.ndarray, boxes: np.ndarray) -> None:
        import cv2
        scale = _CAMERA_WIDTH / frame.shape[1]
        grey = cv2.cvtColor(cv2.resize(frame, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
        if self._first is None:
            background = np.full(grey.shape, 255, np.uint8)
            for x0, y0, x1, y1 in boxes * scale:
                margin = .1 * (x1 - x0)
                background[max(0, int(y0)):int(y1) + 1, max(0, int(x0 - margin)):int(x1 + margin) + 1] = 0
            self._first = grey
            self._points = cv2.goodFeaturesToTrack(grey, 200, .01, 8, mask=background)
        shift = self.shifts[-1] if self.shifts else (0.0, 0.0)
        if self._points is not None and len(self._points):
            def track(source, target, points):
                return cv2.calcOpticalFlowPyrLK(source, target, points, None, winSize=(21, 21), maxLevel=3)[:2]
            moved, there = track(self._first, grey, self._points)
            back, again = track(grey, self._first, moved)
            # 追過去再追回來仍在原處才算數；被人遮住或亮度改變的點會在這裡排除
            good = (there.ravel() == 1) & (again.ravel() == 1) & (np.linalg.norm((back - self._points)[:, 0], axis=1) < .5)
            offsets = (moved - self._points)[good, 0]
            if len(offsets) >= 10:
                middle = np.median(offsets, axis=0)
                if np.median(np.abs(offsets - middle)) < .5:
                    shift = tuple(middle / scale)
        self.shifts.append(shift)


def _follow(frames: list[np.ndarray]) -> list[np.ndarray]:
    """把每格的人依髖部位置接成同一個人；固定式腳踏車旁的人大致留在原地。只出現一下子的人不列入。"""
    people = []
    for index, points in enumerate(frames):
        if not len(points):
            continue
        hips = points[:, 11:13, :2].mean(axis=1)
        sizes = np.linalg.norm(points[:, 5:7, :2].mean(axis=1) - hips, axis=1)
        matched = set()
        if people:
            cost = np.array([[math.dist(hip, person["hip"]) / max(size, person["size"], 1) for person in people]
                             for hip, size in zip(hips, sizes)])
            for row, column in zip(*linear_sum_assignment(cost)):
                if cost[row, column] < .6:
                    person = people[column]
                    person["points"][index] = points[row]
                    person["hip"] = .9 * person["hip"] + .1 * hips[row]
                    person["size"] = .9 * person["size"] + .1 * sizes[row]
                    matched.add(row)
        for row in set(range(len(points))) - matched:
            people.append({"hip": hips[row], "size": sizes[row], "points": {index: points[row]}})
    result = []
    for person in people:
        if len(person["points"]) >= max(5, len(frames) / 3):
            track = np.full((len(frames), 17, 3), np.nan)
            track[list(person["points"])] = list(person["points"].values())
            result.append(track)
    return result


def joint(person: np.ndarray, index: int, smooth: int = 0) -> np.ndarray:
    """某個關節每格的位置；信心不足的格由前後 0.3 秒內的位置補上，補不到為 NaN。"""
    from scipy.signal import medfilt
    place = np.where(person[:, index, 2:] >= MIN_CONFIDENCE, person[:, index, :2], np.nan)
    known = np.flatnonzero(np.isfinite(place[:, 0]))
    if len(known) < 2:
        return np.full_like(place, np.nan)
    frames = np.arange(len(place))
    filled = np.column_stack([np.interp(frames, known, place[known, axis], left=np.nan, right=np.nan) for axis in (0, 1)])
    after = known[np.clip(np.searchsorted(known, frames), 0, len(known) - 1)]
    before = known[np.clip(np.searchsorted(known, frames, side="right") - 1, 0, len(known) - 1)]
    long_gap = after - before > .3 * SAMPLE_FPS
    if smooth:
        valid = np.isfinite(filled[:, 0])
        filled[valid] = np.column_stack([medfilt(filled[valid, axis], smooth) for axis in (0, 1)])
    filled[long_gap] = np.nan
    return filled


def is_side_view(person: np.ndarray) -> bool:
    """從側面拍時兩肩幾乎重疊：側面的肩寬約為軀幹的 0.1 倍，正面約 0.8 倍。"""
    shoulders, hips = person[:, 5:7, :2], person[:, 11:13, :2].mean(axis=1)
    width = np.nanmedian(np.linalg.norm(shoulders[:, 0] - shoulders[:, 1], axis=1))
    trunk = np.nanmedian(np.linalg.norm(shoulders.mean(axis=1) - hips, axis=1))
    return bool(width < .4 * trunk)


def _circling(person: np.ndarray, side: str) -> tuple[float, float]:
    """（腳踝繞圈的規律程度 0–1, 淨圈數）；踩踏時每一步都往同一方向繞，站著或走動時會互相抵消。"""
    ankle = person[person[:, ANKLE[side], 2] >= MIN_CONFIDENCE][:, ANKLE[side], :2]
    if len(ankle) < 60:
        return 0.0, 0.0
    x, y = ankle.T
    centre_x, centre_y, constant = np.linalg.lstsq(np.column_stack([2 * x, 2 * y, np.ones(len(x))]), x * x + y * y, rcond=None)[0]
    radius = math.sqrt(max(constant + centre_x ** 2 + centre_y ** 2, 0))
    thigh = np.nanmedian(np.linalg.norm(person[:, KNEE[side], :2] - person[:, HIP[side], :2], axis=1))
    if not .15 * thigh < radius < .8 * thigh:      # 曲柄長度約為大腿的 0.4 倍
        return 0.0, 0.0
    steps = np.diff(np.unwrap(np.arctan2(y - centre_y, x - centre_x)))
    return float(abs(steps.sum()) / max(np.abs(steps).sum(), 1e-9)), float(steps.sum() / (2 * math.pi))


def find_side_rider(clip: Clip) -> tuple[np.ndarray, str, float] | None:
    """側面影片的（騎乘者, 靠近鏡頭的腳, 規律程度）；畫面不是側面或沒有人在踩踏時回傳 None。

    往前踩時，從右側看是順時針，從左側看是逆時針，所以由繞圈方向就知道拍的是哪一側。
    """
    best = None
    for person in clip.people:
        if not is_side_view(person):
            continue
        for side, direction in (("R", 1), ("L", -1)):
            steadiness, turns = _circling(person, side)
            if steadiness >= .5 and turns * direction >= 2 and (best is None or steadiness > best[2]):
                best = person, side, steadiness
    return best
