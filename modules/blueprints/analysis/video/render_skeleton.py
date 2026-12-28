"""產生骨架影片：在分析區間的原片上疊加骨架、曲柄角度盤與膝角資訊。"""
from __future__ import annotations

import logging
import math
import os
from pathlib import Path

import numpy as np

from modules.services import video_transcode
from .cycle_emg import cycle_angles

logger = logging.getLogger(__name__)

_SKELETON = (255, 255, 255)
_DIAL_RING = (210, 210, 210)
_DIAL_NEEDLE = (0, 209, 255)
_PANEL = (40, 23, 15)
_TEXT = (255, 255, 255)


def _nearest_index(times: np.ndarray, value: float) -> int:
    pos = int(np.searchsorted(times, value))
    if pos <= 0:
        return 0
    if pos >= len(times):
        return len(times) - 1
    return pos - 1 if value - times[pos - 1] <= times[pos] - value else pos


def _system_font(size: int):
    from PIL import ImageFont

    candidates = (
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf",
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/SFNS.ttf"),
    )
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    return ImageFont.truetype(str(path), size) if path else ImageFont.load_default(size=size)


def _draw_text(frame: np.ndarray, text: str, x: int, y: int, font,
               *, fill=_TEXT, stroke_width: int = 0) -> None:
    """以 Pillow 繪製文字（OpenCV 內建字型不支援 ° 等符號），只轉換文字所在區塊。"""
    import cv2
    from PIL import Image, ImageDraw

    left, top, right, bottom = font.getbbox(text)
    width, height = max(1, right - left), max(1, bottom - top)
    frame_height, frame_width = frame.shape[:2]
    x0, y0 = max(0, x - stroke_width), max(0, y - stroke_width)
    x1 = min(frame_width, x + width + stroke_width)
    y1 = min(frame_height, y + height + stroke_width)
    if x1 <= x0 or y1 <= y0:
        return
    crop = Image.fromarray(cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2RGB))
    ImageDraw.Draw(crop).text((x - x0 - left, y - y0 - top), text, font=font,
                              fill=fill, stroke_width=stroke_width, stroke_fill=(0, 0, 0))
    frame[y0:y1, x0:x1] = cv2.cvtColor(np.asarray(crop), cv2.COLOR_RGB2BGR)


def _crank_angle(time: float, cycles: list, crank: dict | None) -> tuple[int, float | None]:
    for index, bounds in enumerate(cycles):
        start, end = float(bounds[0]), float(bounds[1])
        if start <= time < end:
            angles, _measured = cycle_angles(np.array([time], float), start, end, crank)
            return index, float(angles[0])
    return -1, None


def _panel(frame: np.ndarray, x: int, y: int, w: int, h: int, radius: int = 8,
           opacity: float = 0.65) -> None:
    x, y = max(0, x), max(0, y)
    x2, y2 = min(frame.shape[1], x + w), min(frame.shape[0], y + h)
    if x2 <= x or y2 <= y:
        return
    region = frame[y:y2, x:x2]
    tint = np.empty_like(region)
    tint[:] = _PANEL
    frame[y:y2, x:x2] = (region * (1 - opacity) + tint * opacity).astype(np.uint8)


def render_front_skeleton(source_video: Path, rows: list, out_path: Path) -> Path:
    """以已辨識的正面關節產生完整長度的白色骨架影片。"""
    import cv2

    if not rows:
        raise ValueError("正面影片沒有可用的姿態資料。")
    times = np.array([float(row[0]) for row in rows], float)
    cap = cv2.VideoCapture(str(source_video))
    fps = cap.get(cv2.CAP_PROP_FPS)
    width, height = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)), int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if not cap.isOpened() or not math.isfinite(fps) or fps <= 0 or width <= 0 or height <= 0:
        cap.release()
        raise ValueError("無法讀取正面影片。")
    raw = out_path.with_suffix(".raw.mp4")
    raw.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(raw), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    if not writer.isOpened():
        cap.release()
        raise OSError("無法建立正面骨架影片。")
    links = ((5, 6), (5, 7), (7, 9), (6, 8), (8, 10), (5, 11), (6, 12),
             (11, 12), (11, 13), (13, 15), (12, 14), (14, 16))
    try:
        index = 0
        while True:
            ok, frame = cap.read()
            if not ok:
                break
            t = index / fps
            index += 1
            found = _nearest_index(times, t)
            if abs(times[found] - t) <= .15:
                joints = rows[found][1]
                points = [tuple(round(v * size) for v, size in zip(point, (width, height))) if point else None
                          for point in joints]
                for a, b in links:
                    if points[a] and points[b]:
                        cv2.line(frame, points[a], points[b], _SKELETON, max(2, round(height / 240)), cv2.LINE_AA)
                for point in points:
                    if point:
                        cv2.circle(frame, point, max(3, round(height / 150)), _SKELETON, -1, cv2.LINE_AA)
            writer.write(frame)
    finally:
        writer.release()
        cap.release()
    try:
        video_transcode.make_web_playable(raw, out_path)
    finally:
        raw.unlink(missing_ok=True)
    return out_path


def render_skeleton_video(source_video: Path, result: dict, out_path: Path, progress=None) -> Path:
    """逐格疊圖輸出暫存檔，再轉成瀏覽器可播放的 MP4。"""
    import cv2

    rows = result.get("rows") or []
    if not rows:
        raise ValueError("分析結果沒有姿態影格，無法產生骨架影片。")
    cycles = result.get("cycles") or []
    crank = result.get("crank")
    first_cycle_number = int(result.get("first_cycle_number") or 2)
    start_s = float(result.get("source_start_s") or 0.0)
    end_s = float(result.get("source_end_s") or 0.0)
    track = (result.get("poses") or {}).get(result.get("render_slot"), {}).get("rows") or []
    track_times = np.array([float(row[0]) for row in track], float)

    row_times = np.array([float(row[0]) for row in rows], float)

    cap = cv2.VideoCapture(str(source_video))
    if not cap.isOpened():
        raise ValueError("無法讀取原始影片以產生骨架影片。")
    fps = cap.get(cv2.CAP_PROP_FPS)
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    if not math.isfinite(fps) or fps <= 0 or width <= 0 or height <= 0:
        cap.release()
        raise ValueError("原始影片缺少有效的影格率或尺寸。")

    raw_path = out_path.with_suffix(".raw.mp4")
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(str(raw_path), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height))
    if not writer.isOpened():
        cap.release()
        raise OSError("無法建立骨架影片的輸出檔。")

    scale = max(0.5, height / 900)
    hud_font = _system_font(max(18, round(28 * scale)))
    dial_font = _system_font(max(12, round(28 * scale * 0.6)))
    line_w = max(2, round(height / 240))
    dot_r = max(3, round(height / 150))

    try:
        frame_index = -1
        while True:
            if not cap.grab():
                break
            frame_index += 1
            t = frame_index / fps
            if progress and frame_index % max(1, round(fps)) == 0:
                duration = cap.get(cv2.CAP_PROP_FRAME_COUNT) / fps
                progress('render', max(0, min(1, t / max(duration, .001))))
            ok, frame = cap.retrieve()
            if not ok:
                break
            clip_t = t - start_s
            if clip_t < 0 or t > end_s:
                if len(track_times):
                    found = _nearest_index(track_times, t)
                    if abs(track_times[found] - t) <= .15:
                        joints = track[found][1]
                        indices = (5, 11, 13, 15) if result.get('side') == 'L' else (6, 12, 14, 16)
                        points = [tuple(round(v * size) for v, size in zip(joints[index], (width, height)))
                                  if joints[index] is not None else None for index in indices]
                        for a, b in zip(points, points[1:]):
                            if a and b:
                                cv2.line(frame, a, b, _SKELETON, line_w, cv2.LINE_AA)
                        for joint in points:
                            if joint:
                                cv2.circle(frame, joint, dot_r, _SKELETON, -1, cv2.LINE_AA)
                writer.write(frame)
                continue
            row = rows[_nearest_index(row_times, clip_t)]
            landmarks = row[4] if len(row) > 4 and isinstance(row[4], dict) else {}

            def pt(name):
                value = landmarks.get(name)
                if not value:
                    return None
                return int(value[0] * width), int(value[1] * height)

            shoulder, hip, knee, ankle = pt("shoulder"), pt("hip"), pt("knee"), pt("ankle")
            for a, b in ((shoulder, hip), (hip, knee), (knee, ankle)):
                if a and b:
                    cv2.line(frame, a, b, _SKELETON, line_w, cv2.LINE_AA)
            for joint in (shoulder, hip, knee, ankle):
                if joint:
                    cv2.circle(frame, joint, dot_r, _SKELETON, -1, cv2.LINE_AA)

            cycle_index, crank_deg = _crank_angle(clip_t, cycles, crank)
            if crank_deg is not None and ankle:
                _draw_dial(frame, ankle, crank_deg, scale, dial_font)

            knee_angle = row[2] if len(row) > 2 else None
            cycle_text = ("Cycle: %d" % (cycle_index + first_cycle_number)
                          if cycle_index >= 0 else "Cycle: Between cycles")
            knee_text = ("Knee flexion: %.1f°" % (180 - knee_angle)
                         if isinstance(knee_angle, (int, float)) else "Knee flexion: --")
            hud_lines = [cycle_text, knee_text]
            if crank_deg is not None:
                hud_lines.append("Crank angle: %d°" % round(crank_deg))
            _draw_hud(frame, hud_lines, hud_font)
            writer.write(frame)
    finally:
        writer.release()
        cap.release()

    try:
        if progress:
            progress('transcode')
        video_transcode.make_web_playable(raw_path, out_path)
    finally:
        raw_path.unlink(missing_ok=True)
    logger.info("rendered skeleton video %s", out_path.name)
    return out_path


def _draw_dial(frame, ankle, crank_deg, scale, font) -> None:
    """在腳踝旁畫出曲柄角度盤，超出畫面時自動換邊。"""
    import cv2

    radius = max(14, round(28 * scale))
    pad = max(6, round(font.size * 0.35))
    text = "%d°" % round(crank_deg)
    bounds = font.getbbox(text)
    tw, th = bounds[2] - bounds[0], bounds[3] - bounds[1]
    w = radius * 2 + pad * 3 + tw
    h = max(radius * 2, th) + pad * 2
    ax, ay = ankle
    x = ax + 14
    y = ay - h - 10
    if x + w > frame.shape[1] - 4:
        x = ax - 14 - w
    if y < 4:
        y = ay + 10
    x = max(4, min(x, frame.shape[1] - w - 4))
    y = max(4, min(y, frame.shape[0] - h - 4))
    _panel(frame, x, y, w, h)
    cx, cy = x + pad + radius, y + h // 2
    cv2.circle(frame, (cx, cy), radius, _DIAL_RING, max(1, round(scale)), cv2.LINE_AA)
    theta = math.radians(crank_deg - 90)
    tip = (int(cx + radius * math.cos(theta)), int(cy + radius * math.sin(theta)))
    cv2.line(frame, (cx, cy), tip, _DIAL_NEEDLE, max(2, round(scale * 2)), cv2.LINE_AA)
    _draw_text(frame, text, cx + radius + pad, cy - th // 2, font)


def _draw_hud(frame, lines, font) -> None:
    """在右上角列出圈數、膝彎曲角度與曲柄角度。"""
    pad = max(12, round(font.size * 0.9))
    sizes = [font.getbbox(line) for line in lines]
    widths = [bounds[2] - bounds[0] for bounds in sizes]
    heights = [bounds[3] - bounds[1] for bounds in sizes]
    tw = max(widths)
    line_pad = max(2, round(font.size * 0.12))
    gap = 2 * line_pad + max(2, round(font.size * 0.16))
    x = max(pad, frame.shape[1] - tw - pad)
    line_y = pad
    line_height = max(heights)
    for line in lines:
        _panel(frame, x - line_pad, line_y - line_pad,
               tw + 2 * line_pad, line_height + 2 * line_pad, opacity=0.3)
        _draw_text(frame, line, x, line_y, font, fill=_TEXT,
                   stroke_width=max(1, round(font.size / 24)))
        line_y += line_height + gap
