"""Side-view cycling cycle count and knee angle from three YOLO pose points."""

from __future__ import annotations

import math
from statistics import median
from pathlib import Path
from types import SimpleNamespace


YOLO_KEYPOINTS = {"L": (11, 13, 15), "R": (12, 14, 16)}  # hip, knee, ankle


def box_iou(a, b) -> float:
    overlap = max(0, min(a[2], b[2]) - max(a[0], b[0])) * max(0, min(a[3], b[3]) - max(a[1], b[1]))
    union = (a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - overlap
    return overlap / union if union > 0 else 0.0


def select_patient(boxes, roi: dict, previous_box=None):
    """Select the drawn subject, then keep the same detection by box overlap."""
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
    """Internal angle in degrees; return None for unreliable landmarks."""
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
    """Estimate 2D ankle speed in pixels/s over five tracked samples.

    Do not bridge missing detections or large timestamp gaps. These values
    describe motion in the image, not calibrated physical speed.
    """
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
    """Use the reference project's ankle-Y Savitzky–Golay / peak-prominence method.

    Y grows downwards in image coordinates, so a prominent maximum is the
    physical lowest ankle point. Coordinates are normalized; the reference's
    20-pixel prominence is converted using the original frame height.
    """
    empty = {"wave": [], "peaks": [], "cycles": []}
    if len(rows) < 5:
        return empty
    raw = [row[4]["ankle"][1] if row[4] and "ankle" in row[4] else None for row in rows]
    wave = [[row[0], value] for row, value in zip(rows, raw)]
    valid = [value for value in raw if value is not None]
    if len(valid) < 5:
        return {**empty, "wave": wave}

    # The reference uses 11 frames at about 30 fps (~0.37 s). Match that
    # duration when videos are sampled at a different frame rate; 11 samples
    # at 10 fps would smooth over an entire pedal revolution.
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

    # Find peak candidates by prominence, then greedily keep the strongest
    # ones that are at least min_peak_distance_s apart. The old nearest-
    # neighbour local-max check let micro-oscillations near the bottom of
    # each stroke slip through and produce clustered duplicate peaks.
    smoothed = sorted(value for value in smooth if value is not None)
    swing = (smoothed[int(.9 * (len(smoothed)-1))] - smoothed[int(.1 * (len(smoothed)-1))]) if smoothed else 0
    threshold = max(20 / frame_height if frame_height > 0 else .03, .25 * swing)
    # Window used to verify a candidate is the maximum within ±0.3s — this
    # suppresses wobble peaks that are strict local maxima but not the
    # dominant maximum inside one pedal stroke.
    window = max(2, int(.3 / sample_interval))
    # 0.55 s minimum distance ≈ cadence ≤ 110 rpm, which is already a very
    # brisk clinical cycling speed; adjust only if faster cases arise.
    min_peak_distance_s = .55
    candidates = []
    for i in range(1, len(rows) - 1):
        peak = smooth[i]
        if peak is None or smooth[i - 1] is None or smooth[i + 1] is None:
            continue
        if peak <= smooth[i - 1] or peak < smooth[i + 1]:
            continue
        # Enforce dominance inside the ±window region.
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
    cycles = [[rows[a][0], rows[b][0]] for a, b in zip(peaks, peaks[1:])
              if .35 <= rows[b][0] - rows[a][0] <= 3
              and all(0 < rows[j+1][0] - rows[j][0] <= max(.3, 3*sample_interval)
                      for j in range(a, b))]
    accepted = {time for cycle in cycles for time in cycle}
    return {"wave": [[row[0], value] for row, value in zip(rows, smooth)],
            "peaks": [[rows[i][0], smooth[i]] for i in peaks if rows[i][0] in accepted],
            "cycles": cycles}


def bounded_cycle_data(rows: list[list], trace: dict, frame_height: int) -> dict:
    """Keep complete revolutions from the second bottom point onward.

    The first detected cycle carries start-up jitter — peak detector is less
    certain and the rider is still finding cadence — so the clip, trajectory,
    values and HUD all start from the second ankle-lowest point. Downstream
    sees exactly the cycles that are safe to show the clinic or patient.
    """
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


def estimate_emg_anchor(cycles: list[list[float]], pedal_rows: list[dict],
                        emg_rows: list[dict]) -> dict:
    """Align video cycle cadence to pedal cadence when the timing pattern is unique.

    EMG and pedal samples in a session use the same relative time axis. A nearly
    constant cadence has no identifiable offset, so it must not be auto aligned.
    """
    from bisect import bisect_left

    video = [(start + (end - start) / 2, 60 / (end - start)) for start, end in cycles
             if end > start and 25 <= 60 / (end - start) <= 130]
    pedal = []
    for row in pedal_rows:
        try:
            time, cadence = float(row["time_s"]), float(row["cadence_rpm"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(time) and math.isfinite(cadence) and 25 <= cadence <= 130:
            pedal.append((time, cadence))
    pedal.sort()
    unavailable = {"state": "unavailable", "reason": "無法從踏頻資料可靠判定影片與肌電的時間差，請手動對齊。"}
    if len(video) < 5 or len(pedal) < 8 or not emg_rows:
        return unavailable
    video_rates = [rate for _, rate in video]
    pedal_rates = [rate for _, rate in pedal]
    if max(video_rates) - min(video_rates) < 8 or max(pedal_rates) - min(pedal_rates) < 8:
        return unavailable
    times = [time for time, _ in pedal]
    emg_times = []
    for row in emg_rows:
        try:
            time = float(row["time_s"])
        except (KeyError, TypeError, ValueError):
            continue
        if math.isfinite(time):
            emg_times.append(time)
    min_emg = min(emg_times, default=math.inf)
    max_emg = max(emg_times, default=-math.inf)
    if not math.isfinite(min_emg) or not math.isfinite(max_emg):
        return unavailable

    candidates = []
    lower = times[0] - video[-1][0] - 2
    upper = times[-1] - video[0][0] + 2
    for tick in range(math.floor(lower * 5), math.ceil(upper * 5) + 1):
        offset = tick / 5
        errors = []
        for midpoint, rate in video:
            target = midpoint + offset
            index = bisect_left(times, target)
            if index == 0 or index == len(times):
                continue
            left_t, left_rate = pedal[index - 1]
            right_t, right_rate = pedal[index]
            if not 0 < right_t - left_t <= 3:
                continue
            expected = left_rate + (right_rate - left_rate) * (target - left_t) / (right_t - left_t)
            errors.append((rate - expected) ** 2)
        if len(errors) >= max(5, math.ceil(len(video) * .8)):
            candidates.append((math.sqrt(sum(errors) / len(errors)), offset, len(errors)))
    if not candidates:
        return unavailable
    candidates.sort()
    best_error, best_offset, matched = candidates[0]
    rival = next((error for error, offset, _ in candidates if abs(offset - best_offset) >= 2), math.inf)
    anchor = best_offset
    if (best_error > 6 or rival - best_error < 2 or rival < best_error * 1.35
            or not min_emg <= anchor <= max_emg or anchor + cycles[-1][1] > max_emg + 1):
        return unavailable
    return {"state": "automatic", "anchor_s": round(anchor, 2),
            "matched_cycles": matched, "cadence_error_rpm": round(best_error, 1),
            "reason": "已比對影片逐圈踏頻與踏板踏頻變化；請確認影片與肌電使用同一測試時間軸。"}


def analyze_video_angles(video_path: Path, side: str = "R", max_samples: int = 9000,
                         roi: dict | None = None) -> dict:
    """Track only the selected patient's hip, knee and ankle with YOLO26n Pose."""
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
    detector = YOLO("yolo26n-pose.pt")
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
            if not cap.grab():
                break
            if frame_index % step:
                continue
            ok, frame = cap.retrieve()
            if not ok:
                break
            frame_height, frame_width = frame.shape[:2]
            width = frame_width
            # Keep the whole body in the model input. A tight patient box can
            # cut off the ankle or hip and shift pose landmarks substantially.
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
            # Ankle needs the strictest kp_conf — a mislocated ankle by just a
            # few pixels adds false peaks to the vertical-position wave.
            keep = {"hip": .6, "knee": .6, "ankle": .75}
            landmarks = {name: [round(p.x, 4), round(p.y, 4)]
                         for name, p in zip(("hip", "knee", "ankle"), (hip, knee, ankle))
                         if p.visibility >= keep[name]}
            if "ankle" not in landmarks:
                continue
            knee_angle = joint_angle(hip, knee, ankle)
            # Preserve the existing row layout for the browser: knee angle is
            # at index 2, and the selected three landmarks are at index 4.
            rows.append([round(frame_index / fps, 3), None, knee_angle, None, landmarks])
    finally:
        cap.release()
    if not rows:
        raise ValueError("影片中未偵測到足夠清楚的病人髖、膝、踝，請重新框選。")
    for row, speed in zip(rows, ankle_image_speeds(rows, frame_width, frame_height)):
        row.append(speed)
    trace = ankle_cycle_trace(rows, frame_height)
    return {"side": side, "inference_device": inference_device,
            **bounded_cycle_data(rows, trace, frame_height)}
