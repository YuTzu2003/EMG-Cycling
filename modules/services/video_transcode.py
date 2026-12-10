from __future__ import annotations
import logging
import math
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)
_COPY_SAFE_PIX = {"yuv420p"}
_COPY_SAFE_CODEC = {"h264"}

_VIDEO_LINE = re.compile(r": Video:\s*(?P<codec>[A-Za-z0-9_]+)")
_PIX_FMT = re.compile(r"\b(yuvj?[0-9]{3}[a-z0-9]*|nv12|nv21|rgb[a-z0-9]*|bgr[a-z0-9]*|gbrp[a-z0-9]*|gray)\b")
_RESOLUTION = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")


def find_ffmpeg() -> str | None:
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - only when the package is absent
        return None


def probe(path: str | Path, ffmpeg: str | None = None) -> dict:

    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        return {}
    # ffmpeg with no output exits non-zero but prints stream info to stderr.
    result = subprocess.run([ffmpeg, "-hide_banner", "-i", str(path)],
                            capture_output=True, text=True, errors="replace")
    for line in result.stderr.splitlines():
        match = _VIDEO_LINE.search(line)
        if not match:
            continue
        pix = _PIX_FMT.search(line)
        size = _RESOLUTION.search(line)
        return {
            "codec": match.group("codec").lower(),
            "pix_fmt": pix.group(1) if pix else None,
            "width": int(size.group(1)) if size else None,
            "height": int(size.group(2)) if size else None,
        }
    return {}


def web_output_path(source: str | Path) -> Path:
    """Default served-copy path: ``clip.mp4`` → ``clip.web.mp4``."""
    source = Path(source)
    return source.with_suffix(".web" + source.suffix if source.suffix else ".web.mp4")


def make_web_playable(source: str | Path, destination: str | Path | None = None, *,
                      max_height: int = 1080, keep_audio: bool = True,
                      crf: int = 23, ffmpeg: str | None = None) -> Path:

    source = Path(source)
    if not source.is_file():
        raise RuntimeError(f"找不到來源影片：{source}")
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("找不到 ffmpeg（請安裝 imageio-ffmpeg 或將 ffmpeg 加入 PATH）。")

    destination = Path(destination) if destination else web_output_path(source)
    destination.parent.mkdir(parents=True, exist_ok=True)

    info = probe(source, ffmpeg)
    height = info.get("height") or 0
    remux_only = (info.get("codec") in _COPY_SAFE_CODEC
                  and info.get("pix_fmt") in _COPY_SAFE_PIX
                  and (not height or height <= max_height))

    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error", "-i", str(source)]
    if remux_only:
        # Already H.264/yuv420p and small enough: just relocate the moov atom.
        command += ["-c", "copy"]
    else:
        command += [
            "-c:v", "libx264",
            "-profile:v", "high",
            "-level", "4.1",        # extremely widely supported
            "-pix_fmt", "yuv420p",  # required by iOS Safari
            "-crf", str(crf),
            "-maxrate", "6M", "-bufsize", "12M",
            "-preset", "veryfast",
            # Cap height at max_height without ever upscaling; keep width even.
            "-vf", f"scale=-2:'min({max_height},ih)'",
        ]
    if keep_audio:
        command += ["-c:a", "copy"] if remux_only else ["-c:a", "aac", "-b:a", "128k"]
    else:
        command += ["-an"]
    command += ["-movflags", "+faststart"]

    temp = destination.with_name(f"{destination.stem}.{uuid.uuid4().hex[:8]}.tmp.mp4")
    command.append(str(temp))

    mode = "remux" if remux_only else "transcode"
    logger.info("video %s: %s → %s (%s)", mode, source.name, destination.name,
                info.get("codec") or "unknown")
    result = subprocess.run(command, capture_output=True, text=True, errors="replace")
    if result.returncode != 0 or not temp.is_file():
        temp.unlink(missing_ok=True)
        tail = (result.stderr or "").strip().splitlines()[-5:]
        raise RuntimeError(f"影片轉碼失敗（{mode}）：{' / '.join(tail) or '未知錯誤'}")
    os.replace(temp, destination)
    return destination


def make_trimmed_clip(source: str | Path, destination: str | Path, start_s: float,
                      end_s: float, *, ffmpeg: str | None = None) -> Path:
    """Create a frame-accurate browser-playable clip beginning at a cycle boundary."""
    source, destination = Path(source), Path(destination)
    if not source.is_file() or not math.isfinite(start_s) or not math.isfinite(end_s) or not 0 <= start_s < end_s:
        raise ValueError("影片裁切時間無效。")
    ffmpeg = ffmpeg or find_ffmpeg()
    if not ffmpeg:
        raise RuntimeError("找不到 ffmpeg，無法裁切分析影片。")
    destination.parent.mkdir(parents=True, exist_ok=True)
    temp = destination.with_name(f"{destination.stem}.{uuid.uuid4().hex[:8]}.tmp.mp4")
    command = [ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
               "-ss", f"{start_s:.3f}", "-i", str(source), "-t", f"{end_s-start_s:.3f}",
               "-map", "0:v:0", "-map", "0:a?", "-c:v", "libx264", "-preset", "veryfast",
               "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
               "-movflags", "+faststart", str(temp)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, errors="replace")
        if result.returncode != 0 or not temp.is_file():
            tail = (result.stderr or "").strip().splitlines()[-5:]
            raise RuntimeError(f"影片裁切失敗：{' / '.join(tail) or '未知錯誤'}")
        os.replace(temp, destination)
        return destination
    finally:
        temp.unlink(missing_ok=True)


def _main(argv: list[str]) -> int:
    import argparse
    parser = argparse.ArgumentParser(description="將影片轉成所有瀏覽器可播放的 MP4（H.264/yuv420p/faststart）。")
    parser.add_argument("source")
    parser.add_argument("destination", nargs="?")
    parser.add_argument("--max-height", type=int, default=1080)
    parser.add_argument("--no-audio", action="store_true")
    parser.add_argument("--crf", type=int, default=23)
    args = parser.parse_args(argv)
    out = make_web_playable(args.source, args.destination, max_height=args.max_height,
                            keep_audio=not args.no_audio, crf=args.crf)
    print(out)
    return 0


if __name__ == "__main__":  # pragma: no cover
    import sys
    raise SystemExit(_main(sys.argv[1:]))
