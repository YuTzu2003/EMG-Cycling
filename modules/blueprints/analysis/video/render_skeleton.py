"""Burn the tracked leg's skeleton, a crank dial and an English HUD into a video.

Replaces the browser's live canvas overlay (``static/js/video-joint-angles.js``):
instead of drawing the skeleton on top of the player every frame, we render a
real video file once, store it with the session and play that. Only the
analysed range (second BDC onward, ``source_start_s``..``source_end_s``) is
rendered, so the output doubles as the bounded analysis clip.

Design choices (see the session plan):
- Only the selected patient's one leg (hip-knee-ankle) is drawn, reusing the
  keypoints the pose pass already produced in ``result["rows"]`` — no second
  YOLO pass, and no other people in frame are annotated.
- The crank angle comes from ``cycle_emg.cycle_angles`` so the burned dial reads
  exactly the same angle the per-cycle EMG analysis uses.
- All text is English and drawn with the app's system UI sans-serif font through
  Pillow; the crank angle uses "deg" so the label stays portable.
"""
from __future__ import annotations

import logging
import math
import os
from pathlib import Path

import numpy as np

from modules.services import video_transcode
from .cycle_emg import cycle_angles

logger = logging.getLogger(__name__)

# BGR colours (OpenCV order).
_SKELETON = (90, 230, 120)      # green-cyan limb segments and joints
_DIAL_RING = (210, 210, 210)
_DIAL_NEEDLE = (0, 209, 255)    # #ffd100
_PANEL = (40, 23, 15)           # dark slate, blended translucent
_TEXT = (255, 255, 255)


def _nearest_index(times: np.ndarray, value: float) -> int:
    """Index of the row whose time is closest to ``value`` (times are sorted)."""
    pos = int(np.searchsorted(times, value))
    if pos <= 0:
        return 0
    if pos >= len(times):
        return len(times) - 1
    return pos - 1 if value - times[pos - 1] <= times[pos] - value else pos


def _system_font(size: int):
    """Load the app's first system UI font, with portable sans-serif fallbacks."""
    from PIL import ImageFont

    candidates = (
        Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts" / "segoeui.ttf",
        Path("/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/System/Library/Fonts/SFNS.ttf"),
    )
    path = next((candidate for candidate in candidates if candidate.is_file()), None)
    return ImageFont.truetype(str(path), size) if path else ImageFont.load_default(size=size)


def _draw_text(frame: np.ndarray, text: str, x: int, y: int, font) -> None:
    """Draw system-font text into a small frame crop and preserve OpenCV BGR."""
    import cv2
    from PIL import Image, ImageDraw

    left, top, right, bottom = font.getbbox(text)
    width, height = max(1, right - left), max(1, bottom - top)
    frame_height, frame_width = frame.shape[:2]
    x0, y0 = max(0, x), max(0, y)
    x1, y1 = min(frame_width, x + width), min(frame_height, y + height)
    if x1 <= x0 or y1 <= y0:
        return
    crop = Image.fromarray(cv2.cvtColor(frame[y0:y1, x0:x1], cv2.COLOR_BGR2RGB))
    ImageDraw.Draw(crop).text((x - x0 - left, y - y0 - top), text, font=font, fill=_TEXT)
    frame[y0:y1, x0:x1] = cv2.cvtColor(np.asarray(crop), cv2.COLOR_RGB2BGR)


def _crank_angle(time: float, cycles: list, crank: dict | None) -> tuple[int, float | None]:
    """(cycle index, crank angle deg) for a clip time, or (-1, None) between cycles."""
    for index, bounds in enumerate(cycles):
        start, end = float(bounds[0]), float(bounds[1])
        if start <= time < end:
            angles, _measured = cycle_angles(np.array([time], float), start, end, crank)
            return index, float(angles[0])
    return -1, None


def _panel(frame: np.ndarray, x: int, y: int, w: int, h: int, radius: int = 8) -> None:
    """Blend a translucent rounded dark panel onto the frame in place."""
    x, y = max(0, x), max(0, y)
    x2, y2 = min(frame.shape[1], x + w), min(frame.shape[0], y + h)
    if x2 <= x or y2 <= y:
        return
    region = frame[y:y2, x:x2]
    tint = np.empty_like(region)
    tint[:] = _PANEL
    frame[y:y2, x:x2] = (region * 0.35 + tint * 0.65).astype(np.uint8)


def render_skeleton_video(source_video: Path, result: dict, out_path: Path) -> Path:
    """Render the skeleton clip for ``result`` and return the browser-playable file.

    Raises ``ValueError``/``OSError`` on unreadable input; the caller keeps the
    analysis even if this fails.
    """
    import cv2

    rows = result.get("rows") or []
    if not rows:
        raise ValueError("分析結果沒有姿態影格，無法產生骨架影片。")
    cycles = result.get("cycles") or []
    crank = result.get("crank")
    first_cycle_number = int(result.get("first_cycle_number") or 2)
    start_s = float(result.get("source_start_s") or 0.0)
    end_s = float(result.get("source_end_s") or 0.0)

    # Rows carry clip-relative times (bounded_cycle_data); map a clip time to a row.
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
    hud_font = _system_font(max(12, round(28 * scale * 0.62)))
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
            if t < start_s - 1e-6:
                continue
            if t > end_s + 1e-6:
                break
            ok, frame = cap.retrieve()
            if not ok:
                break
            clip_t = t - start_s
            row = rows[_nearest_index(row_times, clip_t)]
            landmarks = row[4] if len(row) > 4 and isinstance(row[4], dict) else {}

            def pt(name):
                value = landmarks.get(name)
                if not value:
                    return None
                return int(value[0] * width), int(value[1] * height)

            hip, knee, ankle = pt("hip"), pt("knee"), pt("ankle")
            for a, b in ((hip, knee), (knee, ankle)):
                if a and b:
                    cv2.line(frame, a, b, _SKELETON, line_w, cv2.LINE_AA)
            for joint in (hip, knee, ankle):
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
        video_transcode.make_web_playable(raw_path, out_path)
    finally:
        raw_path.unlink(missing_ok=True)
    logger.info("rendered skeleton video %s", out_path.name)
    return out_path


def _draw_dial(frame, ankle, crank_deg, scale, font) -> None:
    """Small crank dial near the ankle: 0 deg points up, turning clockwise."""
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
    theta = math.radians(crank_deg - 90)            # 0 deg up, clockwise
    tip = (int(cx + radius * math.cos(theta)), int(cy + radius * math.sin(theta)))
    cv2.line(frame, (cx, cy), tip, _DIAL_NEEDLE, max(2, round(scale * 2)), cv2.LINE_AA)
    _draw_text(frame, text, cx + radius + pad, cy - th // 2, font)


def _draw_hud(frame, lines, font) -> None:
    """Top-right panel with the cycle/crank and knee-flexion readout."""
    pad = max(6, round(font.size * 0.35))
    sizes = [font.getbbox(line) for line in lines]
    widths = [bounds[2] - bounds[0] for bounds in sizes]
    heights = [bounds[3] - bounds[1] for bounds in sizes]
    tw = max(widths)
    th = max(heights)
    gap = round(th * 1.7)
    w = tw + pad * 2
    h = pad * 2 + sum(heights) + gap * (len(lines) - 1)
    x = frame.shape[1] - w - pad
    y = pad
    _panel(frame, x, y, w, h)
    line_y = y + pad
    for index, line in enumerate(lines):
        _draw_text(frame, line, x + pad, line_y, font)
        line_y += heights[index] + gap
