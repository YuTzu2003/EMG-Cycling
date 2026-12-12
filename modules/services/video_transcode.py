"""把上傳影片轉成瀏覽器都能播放的 MP4（H.264／yuv420p／faststart）。"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)
MAX_HEIGHT = 1080

_VIDEO_LINE = re.compile(r": Video:\s*(?P<codec>[A-Za-z0-9_]+)")
_PIX_FMT = re.compile(r"\b(yuvj?[0-9]{3}[a-z0-9]*|nv12|nv21|rgb[a-z0-9]*|bgr[a-z0-9]*|gbrp[a-z0-9]*|gray)\b")
_RESOLUTION = re.compile(r"\b\d{2,5}x(\d{2,5})\b")


def find_ffmpeg() -> str | None:
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


def describe(path: Path) -> str:
    """ffmpeg 印出的檔案資訊（編碼、解析度、拍攝時間等）；讀不到時回傳空字串。"""
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        return ""
    try:
        return subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)], capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=20).stderr or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _can_copy(path: Path) -> bool:
    """已經是 H.264／yuv420p 且不超過 1080p 的影片只需重新封裝，不必重新編碼。"""
    for line in describe(path).splitlines():
        video = _VIDEO_LINE.search(line)
        if video:
            pixel, size = _PIX_FMT.search(line), _RESOLUTION.search(line)
            return (video.group("codec").lower() == "h264" and pixel is not None and pixel.group(1) == "yuv420p"
                    and (size is None or int(size.group(1)) <= MAX_HEIGHT))
    return False


def make_web_playable(source: Path, destination: Path) -> None:
    if not source.is_file():
        raise RuntimeError(f"找不到來源影片：{source}")
    ffmpeg = find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("找不到 ffmpeg（請安裝 imageio-ffmpeg 或將 ffmpeg 加入 PATH）。")

    mode = "remux" if _can_copy(source) else "transcode"
    codec = ["-c", "copy", "-c:a", "copy"] if mode == "remux" else [
        "-c:v", "libx264", "-profile:v", "high", "-level", "4.1", "-pix_fmt", "yuv420p",
        "-crf", "23", "-maxrate", "6M", "-bufsize", "12M", "-preset", "veryfast",
        "-vf", f"scale=-2:'min({MAX_HEIGHT},ih)'", "-c:a", "aac", "-b:a", "128k"]
    # 先寫到暫存檔，成功後才取代，播放中的頁面不會讀到寫了一半的影片。
    temp = destination.with_name(f"{destination.stem}.{uuid.uuid4().hex[:8]}.tmp.mp4")
    logger.info("video %s: %s → %s", mode, source.name, destination.name)
    result = subprocess.run([ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source), *codec,
                             "-movflags", "+faststart", str(temp)],
                            capture_output=True, text=True, errors="replace")
    if result.returncode != 0 or not temp.is_file():
        temp.unlink(missing_ok=True)
        tail = (result.stderr or "").strip().splitlines()[-5:]
        raise RuntimeError(f"影片轉碼失敗（{mode}）：{' / '.join(tail) or '未知錯誤'}")
    os.replace(temp, destination)
