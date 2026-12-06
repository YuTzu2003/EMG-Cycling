"""Transcode session videos into a format every browser can play.

GoPro cameras usually record HEVC (H.265); Safari, Chrome and Firefox mostly
refuse to play HEVC in an HTML5 ``<video>`` element. This service converts a
source recording into a web-safe MP4 so the analysis-record video area plays on
iOS, Android and desktop alike:

* video  : H.264 (High\\@4.1), ``yuv420p``   → universal support, incl. iOS Safari
* audio  : AAC, kept for audible sync cues  (``keep_audio=False`` to drop it)
* mp4    : ``+faststart`` (moov atom first) → play / seek while still loading
* size   : downscaled to ≤ 1080p lines      → smaller files, faster upload

**Fast path:** a source that is *already* H.264 + ``yuv420p`` and within the
height limit is only **remuxed** (stream-copied) with ``+faststart`` — lossless
and a few seconds — instead of being fully re-encoded.

ffmpeg is located from ``PATH`` first, then the pip-bundled ``imageio-ffmpeg``
binary, so a standalone deployment needs no system install.

The encoder parameters mirror the proven iOS-playback settings from the
author's earlier ``pose_estimation`` project, with audio retained and a remux
fast path added.
"""
from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

# H.264 pixel formats a browser's <video> decodes directly. ``yuvj420p``
# (full-range) is deliberately excluded so it is normalised to ``yuv420p``.
_COPY_SAFE_PIX = {"yuv420p"}
_COPY_SAFE_CODEC = {"h264"}

_VIDEO_LINE = re.compile(r": Video:\s*(?P<codec>[A-Za-z0-9_]+)")
_PIX_FMT = re.compile(r"\b(yuvj?[0-9]{3}[a-z0-9]*|nv12|nv21|rgb[a-z0-9]*|bgr[a-z0-9]*|gbrp[a-z0-9]*|gray)\b")
_RESOLUTION = re.compile(r"\b(\d{2,5})x(\d{2,5})\b")


def find_ffmpeg() -> str | None:
    """Return an ffmpeg executable: system ``PATH`` first, then imageio-ffmpeg."""
    system = shutil.which("ffmpeg")
    if system:
        return system
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:  # pragma: no cover - only when the package is absent
        return None


def probe(path: str | Path, ffmpeg: str | None = None) -> dict:
    """Read the first video stream's codec, pixel format and size via ffmpeg.

    Uses ffmpeg itself (``imageio-ffmpeg`` ships no ffprobe). Returns an empty
    dict when nothing can be read, so callers fall back to a full transcode.
    """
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
    """Produce a browser-playable MP4 next to (not replacing) ``source``.

    Returns the path of the web-safe copy. Raises ``RuntimeError`` when ffmpeg
    is unavailable or the conversion fails — HEVC cannot be made playable
    without it, so the caller should surface that rather than serve a file no
    browser can open.
    """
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
        # ``copy`` keeps GoPro's already-AAC track on the remux path; the
        # transcode path re-encodes whatever audio exists to AAC.
        command += ["-c:a", "copy"] if remux_only else ["-c:a", "aac", "-b:a", "128k"]
    else:
        command += ["-an"]
    command += ["-movflags", "+faststart"]

    # Write to a sibling temp file, then atomically move into place. The output
    # is a new derived file, so the original recording is never touched.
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
