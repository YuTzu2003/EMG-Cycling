"""影片姿勢分析：YOLO 偵測髖、膝、踝，再從腳踝軌跡找出踩踏週期與曲柄角度。"""
from __future__ import annotations

import math

import numpy as np
from scipy.signal import savgol_filter
from statistics import median
from pathlib import Path
from types import SimpleNamespace


YOLO_KEYPOINTS = {"L": (11, 13, 15), "R": (12, 14, 16)}
YOLO_MODEL = Path(__file__).resolve().parents[4] / "yolo26n-pose.pt"


def box_iou(a, b) -> float:
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - overlap
    return overlap / union if union > 0 else 0.0


def select_patient(boxes, roi: dict, previous_box=None):
    """多人入鏡時選出病人：起始框需與使用者框選重疊，之後以上一格的位置追蹤。"""
    region = (roi['x'], roi['y'], roi['x'] + roi['w'], roi['y'] + roi['h'])
    candidates = []
    for index, box in enumerate(boxes):
        start_score = box_iou(box, region)
        if start_score < .08:
            continue
        score = start_score if previous_box is None else box_iou(box, previous_box)
        if previous_box is not None and score < .15:
            continue
        candidates.append((score, index, box))
    return max(candidates) if candidates else None


def joint_angle(a, vertex, b) -> float | None:
    """三點夾角；任一關鍵點信心不足時不計算。"""
    points = (a, vertex, b)
    if any(p.visibility < 0.5 or p.presence < 0.5 for p in points):
        return None
    ux, uy = a.x - vertex.x, a.y - vertex.y
    vx, vy = b.x - vertex.x, b.y - vertex.y
    norm = math.hypot(ux, uy) * math.hypot(vx, vy)
    if norm < 1e-9:
        return None
    return round(math.degrees(math.acos(max(-1.0, min(1.0, (ux * vx + uy * vy) / norm)))), 1)


def ankle_image_speeds(rows: list[list], frame_width: int, frame_height: int) -> list[float | None]:
    """以前後各兩格估計腳踝的畫面速度；中間有缺格時留空。"""
    intervals = [rows[i][0] - rows[i - 1][0] for i in range(1, len(rows))
                 if 0 < rows[i][0] - rows[i - 1][0] <= .3]
    gap_limit = max(.05, 1.75 * median(intervals)) if intervals else .25
    speeds: list[float | None] = []
    for index in range(len(rows)):
        left, right = index - 2, index + 2
        if left < 0 or right >= len(rows) or any(
            not 0 < rows[j + 1][0] - rows[j][0] <= gap_limit for j in range(left, right)
        ):
            speeds.append(None)
            continue
        start = rows[left][4].get("ankle")
        end = rows[right][4].get("ankle")
        if start is None or end is None:
            speeds.append(None)
            continue
        elapsed = rows[right][0] - rows[left][0]
        speeds.append(round(math.hypot((end[0] - start[0]) * frame_width,
                                       (end[1] - start[1]) * frame_height) / elapsed, 1))
    return speeds


def ankle_cycle_trace(rows: list[list], frame_height: int = 720) -> dict:
    """由腳踝高度找出每圈最低點。

    先做 Savitzky-Golay 平滑，再以突出程度與最短間隔挑出波峰，
    最後用拋物線內插取得比影格更細的時間。
    """
    empty = {"wave": [], "peaks": [], "cycles": []}
    if len(rows) < 5:
        return empty
    raw = [row[4]["ankle"][1] if row[4] and "ankle" in row[4] else None for row in rows]
    wave = [[row[0], value] for row, value in zip(rows, raw)]
    valid = [value for value in raw if value is not None]
    if len(valid) < 5:
        return {**empty, "wave": wave}

    # 依取樣間隔選擇平滑視窗（約 0.37 秒），各長度的 Savitzky-Golay 係數。
    kernels = {11: ([-36, 9, 44, 69, 84, 89, 84, 69, 44, 9, -36], 429),
               9: ([-21, 14, 39, 54, 59, 54, 39, 14, -21], 231),
               7: ([-2, 3, 6, 7, 6, 3, -2], 21),
               5: ([-3, 12, 17, 12, -3], 35)}
    intervals = [rows[i][0] - rows[i-1][0] for i in range(1, len(rows))
                 if 0 < rows[i][0] - rows[i-1][0] <= .3]
    sample_interval = median(intervals) if intervals else .1
    target_size = min(kernels, key=lambda size: abs(size * sample_interval - 11 / 30))
    smooth = [None] * len(rows)
    start = 0
    for i in range(1, len(rows) + 1):
        gap = i < len(rows) and (raw[i] is None or raw[i - 1] is None
                                 or rows[i][0] - rows[i - 1][0] > .3)
        if i != len(rows) and not gap:
            continue
        end = i if not gap or raw[i - 1] is not None else i - 1
        length = end - start
        size = max((size for size in kernels if size <= target_size and size <= length), default=0)
        if size:
            weights, denominator = kernels[size]
            radius = size // 2
            for j in range(start + radius, end - radius):
                smooth[j] = sum(raw[j + k - radius] * weight
                                for k, weight in enumerate(weights)) / denominator
        start = i if i == len(rows) or raw[i] is not None else i + 1

    # 最低點必須明顯突出：至少 20 像素，或整體擺幅的四分之一。
    smoothed = sorted(value for value in smooth if value is not None)
    swing = (smoothed[int(.9 * (len(smoothed)-1))] - smoothed[int(.1 * (len(smoothed)-1))]) if smoothed else 0
    threshold = max(20 / frame_height if frame_height > 0 else .03, .25 * swing)
    window = max(2, int(.3 / sample_interval))
    min_peak_distance_s = .55
    candidates = []
    for i in range(1, len(rows) - 1):
        peak = smooth[i]
        if peak is None or smooth[i - 1] is None or smooth[i + 1] is None:
            continue
        if peak <= smooth[i - 1] or peak < smooth[i + 1]:
            continue
        dominated = False
        for j in range(max(0, i - window), min(len(smooth), i + window + 1)):
            other = smooth[j]
            if j != i and other is not None and other > peak:
                dominated = True; break
        if dominated:
            continue
        left_min = peak
        j = i - 1
        while j >= 0 and smooth[j] is not None and smooth[j] <= peak:
            left_min = min(left_min, smooth[j])
            j -= 1
        right_min = peak
        j = i + 1
        while j < len(rows) and smooth[j] is not None and smooth[j] <= peak:
            right_min = min(right_min, smooth[j])
            j += 1
        prominence = peak - max(left_min, right_min)
        if prominence > threshold:
            candidates.append((prominence, i))
    candidates.sort(reverse=True)
    chosen_times = []
    peaks = []
    for _, idx in candidates:
        t = rows[idx][0]
        if any(abs(t - other) < min_peak_distance_s for other in chosen_times):
            continue
        chosen_times.append(t)
        peaks.append(idx)
    peaks.sort()

    def bottom_time(i: int) -> float:
        y0, y1, y2 = smooth[i - 1], smooth[i], smooth[i + 1]
        t0, t1, t2 = rows[i - 1][0], rows[i][0], rows[i + 1][0]
        curvature = y0 - 2 * y1 + y2
        if curvature >= 0 or abs((t2 - t1) - (t1 - t0)) > 1e-3:
            return t1
        shift = .5 * (y0 - y2) / curvature
        return round(t1 + max(-.5, min(.5, shift)) * (t2 - t1), 4)

    cycles = [[bottom_time(a), bottom_time(b)] for a, b in zip(peaks, peaks[1:])
              if .35 <= rows[b][0] - rows[a][0] <= 3
              and all(0 < rows[j+1][0] - rows[j][0] <= max(.3, 3*sample_interval)
                      for j in range(a, b))]
    accepted = {time for cycle in cycles for time in cycle}
    return {"wave": [[row[0], value] for row, value in zip(rows, smooth)],
            "peaks": [[bottom_time(i), smooth[i]] for i in peaks if bottom_time(i) in accepted],
            "cycles": cycles}


def _fit_ellipse(x: np.ndarray, y: np.ndarray):
    """直接最小平方法擬合橢圓（Halir & Flusser），回傳圓心與二次式。"""
    d1 = np.column_stack([x * x, x * y, y * y])
    d2 = np.column_stack([x, y, np.ones_like(x)])
    s1, s2, s3 = d1.T @ d1, d1.T @ d2, d2.T @ d2
    try:
        t = -np.linalg.solve(s3, s2.T)
    except np.linalg.LinAlgError:
        return None
    m = s1 + s2 @ t
    m = np.array([m[2] / 2, -m[1], m[0] / 2])
    values, vectors = np.linalg.eig(m)
    vectors = np.real(vectors)
    condition = 4 * vectors[0] * vectors[2] - vectors[1] ** 2
    if not np.any(condition > 0):
        return None
    a, b, c = vectors[:, np.argmax(condition > 0)]
    d, e, f = t @ np.array([a, b, c])
    det = b * b - 4 * a * c
    if det >= 0:
        return None
    centre = np.array([(2 * c * d - b * e) / det, (2 * a * e - b * d) / det])
    q = np.array([[a, b / 2], [b / 2, c]])
    k = centre @ q @ centre - f
    if not np.isfinite(k) or k == 0:
        return None
    q = q / k
    if np.any(np.linalg.eigvalsh(q) <= 0):
        return None
    return centre, q


def crank_angle_track(rows: list[list], cycles: list[list]) -> dict | None:
    """把腳踝軌跡擬合成橢圓並還原為圓，換算連續曲柄角度；品質不足時回傳 None。"""
    points = [(row[0], *row[4]["ankle"]) for row in rows if row[4] and "ankle" in row[4]]
    if len(points) < 30 or len(cycles) < 2:
        return None
    t, x, y = (np.asarray(column, float) for column in zip(*points))
    # 先擬合一次，排除離群點後再擬合一次。
    keep = np.ones(len(t), bool)
    for _ in range(2):
        fit = _fit_ellipse(x[keep], y[keep])
        if fit is None:
            return None
        centre, q = fit
        values, vectors = np.linalg.eigh(q)
        root = vectors @ np.diag(np.sqrt(values)) @ vectors.T
        unit = (np.column_stack([x, y]) - centre) @ root
        radius = np.hypot(unit[:, 0], unit[:, 1])
        error = np.abs(radius - 1)
        spread = np.median(error[keep]) * 1.4826 + 1e-6
        keep = error <= max(.15, 4 * spread)
    axes = 1 / np.sqrt(values)
    if axes.max() / axes.min() > 5 or keep.mean() < .8:
        return None
    t = t[keep]
    angle = np.degrees(np.unwrap(np.arctan2(unit[keep, 1], unit[keep, 0])))
    if np.median(np.diff(angle)) < 0:
        angle = -angle
    breaks = np.flatnonzero(np.diff(t) > .3) + 1
    for run in np.split(np.arange(len(t)), breaks):
        if len(run) >= 7:
            angle[run] = savgol_filter(angle[run], 7, 2)
    # 以每圈最低點校正角度起點，使最低點為 180°。
    bdc_times = np.array([cycle[0] for cycle in cycles] + [cycles[-1][1]], float)
    at_bdc = np.interp(bdc_times, t, angle)
    residual = np.angle(np.exp(1j * np.radians(at_bdc)))
    offset = np.degrees(np.angle(np.mean(np.exp(1j * residual))))
    spread_bdc = np.degrees(np.angle(np.exp(1j * (residual - np.radians(offset)))))
    turns = np.diff(at_bdc)
    if np.mean(np.abs(turns - 360) < 60) < .8:
        return None
    angle = angle - offset + 180
    return {"t": [round(float(value), 4) for value in t],
            "angle": [round(float(value), 2) for value in angle],
            "bdc_sd_deg": round(float(np.std(spread_bdc)), 2),
            "turn_sd_deg": round(float(np.std(turns)), 2),
            "fit_rmse": round(float(np.sqrt(np.mean(error[keep] ** 2))), 4)}


def bounded_cycle_data(rows: list[list], trace: dict, frame_height: int) -> dict:
    """略過起步的第一圈，並把時間改為從第二圈最低點起算。"""
    if len(trace["cycles"]) < 2:
        raise ValueError("找不到兩個以上完整踩踏週期以便剪掉第一圈，請用較長的側面影片或重新框選病人。")
    source_start_s = trace["cycles"][1][0]
    source_end_s = trace["cycles"][-1][1]
    usable_cycles = trace["cycles"][1:]
    clipped_rows = [row.copy() for row in rows if source_start_s <= row[0] <= source_end_s]

    def relative(time: float) -> float:
        return round(time - source_start_s, 3)

    for row in clipped_rows:
        row[0] = relative(row[0])
    return {"duration_s": relative(source_end_s), "frame_height": frame_height,
            "source_start_s": source_start_s, "source_end_s": source_end_s,
            "skipped_cycle_count": 1, "first_cycle_number": 2,
            "analysis_start_s": 0, "analysis_end_s": relative(source_end_s),
            "rows": clipped_rows,
            "cycles": [[relative(start), relative(end)] for start, end in usable_cycles],
            "ankle_trace": [[relative(t), value] for t, value in trace["wave"]
                            if source_start_s <= t <= source_end_s],
            "cycle_peaks": [[relative(t), value] for t, value in trace["peaks"]
                            if source_start_s <= t <= source_end_s],
            "sampled_frames": len(clipped_rows)}


def analyze_video_angles(video_path: Path, side: str = "R", max_samples: int = 9000,
                         roi: dict | None = None, progress=None) -> dict:
    """逐格偵測姿勢並整理成週期資料；取樣約 25 fps，有 GPU 時自動使用。"""
    if side not in YOLO_KEYPOINTS:
        raise ValueError("請選擇左腳或右腳。")
    if roi is None or any(not math.isfinite(roi.get(k, float('nan'))) for k in ('x', 'y', 'w', 'h')):
        raise ValueError("請先在影片上框選病人。")
    if not (0 <= roi['x'] < 1 and 0 <= roi['y'] < 1 and .04 <= roi['w'] <= 1 - roi['x']
            and .04 <= roi['h'] <= 1 - roi['y']):
        raise ValueError("框選範圍不正確，請重新框選病人。")
    import cv2
    import torch
    from ultralytics import YOLO

    use_gpu = torch.cuda.is_available()
    inference_device = f"GPU: {torch.cuda.get_device_name(0)}" if use_gpu else "CPU"
    detector = YOLO(str(YOLO_MODEL) if YOLO_MODEL.is_file() else YOLO_MODEL.name)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise ValueError("無法讀取影片。")
    fps = cap.get(cv2.CAP_PROP_FPS)
    frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    if not math.isfinite(fps) or fps <= 0 or frames <= 0:
        cap.release()
        raise ValueError("影片缺少有效的影格率或長度。")
    step = max(1, math.ceil(frames / max_samples), round(fps / 25))
    rows = []
    previous_box = None
    frame_height = frame_width = 0
    try:
        for frame_index in range(frames):
            if progress and frame_index % max(1, frames // 200) == 0:
                progress(frame_index / frames)
            if not cap.grab():
                break
            if frame_index % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            frame_height, frame_width = frame.shape[:2]
            width = frame_width
            detected = detector.predict(frame, verbose=False,
                                        imgsz=640, conf=.3, device=0 if use_gpu else "cpu")[0]
            if detected.boxes is None or detected.keypoints is None or len(detected.boxes) == 0:
                continue
            boxes = detected.boxes.xyxy.cpu().numpy()
            joints = detected.keypoints.xy.cpu().numpy()
            confidence = detected.keypoints.conf.cpu().numpy() if detected.keypoints.conf is not None else None
            normalized_boxes = [tuple(box / [width, frame_height, width, frame_height]) for box in boxes]
            selected = select_patient(normalized_boxes, roi, previous_box)
            if selected is None:
                continue
            _, index, previous_box = selected

            def point(keypoint_index):
                x, y = joints[index, keypoint_index]
                conf = float(confidence[index, keypoint_index]) if confidence is not None else 1.0
                return SimpleNamespace(x=float(x / width), y=float(y / frame_height),
                                       visibility=conf, presence=conf)

            hip, knee, ankle = (point(index) for index in YOLO_KEYPOINTS[side])
            keep = {"hip": .6, "knee": .6, "ankle": .75}
            landmarks = {name: [round(p.x, 4), round(p.y, 4)]
                         for name, p in zip(("hip", "knee", "ankle"), (hip, knee, ankle))
                         if p.visibility >= keep[name]}
            if "ankle" not in landmarks:
                continue
            knee_angle = joint_angle(hip, knee, ankle)
            rows.append([round(frame_index / fps, 3), None, knee_angle, None, landmarks])
    finally:
        cap.release()
    if not rows:
        raise ValueError("影片中未偵測到足夠清楚的病人髖、膝、踝，請重新框選。")
    for row, speed in zip(rows, ankle_image_speeds(rows, frame_width, frame_height)):
        row.append(speed)
    trace = ankle_cycle_trace(rows, frame_height)
    result = {"side": side, "inference_device": inference_device,
              **bounded_cycle_data(rows, trace, frame_height)}
    result["crank"] = crank_angle_track(result["rows"], result["cycles"])
    return result
