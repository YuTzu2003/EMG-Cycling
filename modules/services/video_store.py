"""Per-test video storage, kept inside the test's own session folder.

Each test has one folder holding everything about it; videos live in its
``videos/`` subfolder::

    data/sessions/<test_id>/videos/

They sit beside the raw CSVs and the ``cache/`` subfolder but are independent of
both: cache invalidation only clears ``cache/``, and re-saving the raw data only
rewrites the top-level CSVs, so uploaded videos survive either.

A test has two camera slots (``video1`` / ``video2``). Each slot holds a single
playable file whose name embeds both the slot (for routing) and the user's
uploaded filename (for display/download), so no sidecar file is needed::

    videos/video1.<uploaded name>.mp4

The browser plays, shows and downloads this one file; the slot prefix is an
internal detail, while the page and the download use the clean uploaded name.
The original upload is written to a temporary ``.incoming/`` file only while it
is transcoded, then deleted — exactly one file per slot remains on disk.
"""
from __future__ import annotations

import json
import logging
import re
import shutil
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from modules.services.analysis_cache import session_directory
from modules.services import video_transcode

logger = logging.getLogger(__name__)

SLOTS = ("video1", "video2")
SLOT_LABELS = {"video1": "攝影機 1", "video2": "攝影機 2"}
# Container formats a clinician might upload from the clinic PC.
ALLOWED_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}

# Transcoding runs off the request thread so the upload POST returns as soon as
# the bytes land on disk. A small pool bounds concurrent ffmpeg processes (each
# one is CPU-heavy); a couple of cameras uploaded back-to-back queue up rather
# than thrashing the machine. Daemon threads so they never block shutdown.
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-transcode")

# Per-slot job state the browser polls while a background transcode runs.
STATE_PROCESSING = "processing"
STATE_READY = "ready"
STATE_ERROR = "error"


def _videos_dir(test_id: str) -> Path:
    return session_directory(test_id) / "videos"


def _incoming_dir(test_id: str) -> Path:
    return _videos_dir(test_id) / ".incoming"


def _job_path(test_id: str, slot: str) -> Path:
    return _videos_dir(test_id) / f"{slot}.job.json"


def _write_job(test_id: str, slot: str, **fields) -> None:
    """Persist a slot's background-job status so the browser can poll it."""
    fields["updated"] = time.time()
    path = _job_path(test_id, slot)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.warning("無法寫入轉碼狀態檔：%s", path)


def _read_job(test_id: str, slot: str) -> dict | None:
    path = _job_path(test_id, slot)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _clear_job(test_id: str, slot: str) -> None:
    _job_path(test_id, slot).unlink(missing_ok=True)


def _safe_stem(filename: str) -> str:
    """Normalise an uploaded filename into a safe stem (no extension).

    Keeps CJK and other letters (unlike ``secure_filename``) but strips any
    directory part, control characters and characters illegal on common file
    systems, collapses whitespace and caps the length.
    """
    stem = Path(filename or "").name
    stem = unicodedata.normalize("NFC", Path(stem).stem)
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    return stem[:100] or "video"


def _slot_path(test_id: str, slot: str) -> Path | None:
    """Return the single stored file for a camera slot, if any."""
    if slot not in SLOTS:
        return None
    directory = _videos_dir(test_id)
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob(f"{slot}.*.mp4")):
        if path.is_file() and not path.name.lower().endswith(".source.mp4"):
            return path
    return None


def _display_name(path: Path, slot: str) -> str:
    """Strip the internal ``<slot>.`` prefix to show the user's filename."""
    name = path.name
    prefix = f"{slot}."
    return name[len(prefix):] if name.startswith(prefix) else name


def get_web_path(test_id: str, slot: str) -> Path | None:
    """Return the playable file for a slot, for streaming/download."""
    return _slot_path(test_id, slot)


def has_video(test_id: str, slot: str) -> bool:
    return _slot_path(test_id, slot) is not None


def download_name(test_id: str, slot: str) -> str:
    path = _slot_path(test_id, slot)
    return _display_name(path, slot) if path else f"{slot}.mp4"


def slot_status(test_id: str, slot: str) -> dict | None:
    """Return a slot's current display state, or ``None`` when it is empty.

    A playable file always wins: if it exists the slot is ``ready`` and any
    stale job marker is cleaned up. Otherwise the background-job marker decides
    between ``processing`` and ``error``.
    """
    if slot not in SLOTS:
        return None
    path = _slot_path(test_id, slot)
    if path:
        _clear_job(test_id, slot)  # file present ⇒ job finished; drop the marker
        return {"slot": slot, "label": SLOT_LABELS[slot],
                "state": STATE_READY, "name": _display_name(path, slot),
                "size": path.stat().st_size}
    job = _read_job(test_id, slot)
    if job and job.get("state") in (STATE_PROCESSING, STATE_ERROR):
        return {"slot": slot, "label": SLOT_LABELS[slot],
                "state": job["state"], "name": job.get("name", ""),
                "size": 0, "message": job.get("message", "")}
    return None


def present(test_id: str) -> dict[str, dict]:
    """Map each camera slot that has a video (ready/processing/error) to info."""
    found: dict[str, dict] = {}
    for slot in SLOTS:
        status = slot_status(test_id, slot)
        if status:
            found[slot] = status
    return found


def save_upload(test_id: str, slot: str, file_storage) -> dict:
    """Store one camera slot's upload and transcode it in the background.

    Streams the upload straight to disk (the only part the request waits on),
    marks the slot ``processing`` and hands the slow ffmpeg transcode to a
    background worker, so the upload POST returns as soon as the bytes land.
    Raises ``ValueError`` for an unusable upload. Transcoding failures surface
    later through :func:`slot_status` (state ``error``), not from this call.
    """
    if slot not in SLOTS:
        raise ValueError("未知的攝影機來源。")
    filename = getattr(file_storage, "filename", "") or ""
    if not filename:
        raise ValueError("沒有收到影片檔案。")
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_SUFFIXES:
        raise ValueError("影片格式不支援，請上傳 MP4／MOV 等常見影片檔。")

    directory = _videos_dir(test_id)
    incoming = _incoming_dir(test_id)
    directory.mkdir(parents=True, exist_ok=True)
    incoming.mkdir(parents=True, exist_ok=True)

    stem = _safe_stem(filename)
    web = directory / f"{slot}.{stem}.mp4"
    # A unique incoming name so a replacement upload never collides with the
    # source a still-running transcode is reading.
    source = incoming / f"{slot}.{stem}.{int(time.time()*1000):x}{suffix}"
    display = _display_name(web, slot)

    # Stream straight to disk; a multi-gigabyte upload never enters memory. This
    # is the only slow step the request blocks on.
    file_storage.save(str(source))
    _write_job(test_id, slot, state=STATE_PROCESSING, name=display)
    _EXECUTOR.submit(_transcode_job, test_id, slot, source, web)
    logger.info("queued transcode %s for %s (%s)", web.name, test_id, slot)
    return {"slot": slot, "label": SLOT_LABELS[slot],
            "name": display, "state": STATE_PROCESSING, "size": 0}


def _transcode_job(test_id: str, slot: str, source: Path, web: Path) -> None:
    """Background worker: transcode one upload to a playable file.

    Runs off the request thread. On success the single playable ``web`` file
    remains and the job marker is cleared; on failure the marker records the
    error for the browser to show. The temporary source is always removed.
    """
    try:
        video_transcode.make_web_playable(source, web)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the user
        web.unlink(missing_ok=True)
        logger.exception("背景轉碼失敗 %s (%s)", test_id, slot)
        _write_job(test_id, slot, state=STATE_ERROR,
                   name=_display_name(web, slot), message=str(exc))
        return
    finally:
        source.unlink(missing_ok=True)
        _prune_empty(_incoming_dir(test_id))
    # Drop any previous file for this slot that has a different name.
    for old in web.parent.glob(f"{slot}.*.mp4"):
        if old != web and old.is_file():
            try:
                old.unlink()
            except OSError:
                logger.warning("舊影片檔暫時無法刪除：%s", old)
    _clear_job(test_id, slot)
    logger.info("stored video %s for %s (%s)", web.name, test_id, slot)


def delete(test_id: str, slot: str) -> bool:
    """Remove one camera slot's video.

    Returns ``True`` only when the file is gone afterwards. On Windows a file
    being streamed to a browser cannot be unlinked; the error is swallowed and
    ``False`` returned so the caller can ask the user to retry.
    """
    path = _slot_path(test_id, slot)
    if path is None:
        # No playable file: clear a lingering error/processing marker so the
        # user can dismiss a failed upload.
        if _read_job(test_id, slot):
            _clear_job(test_id, slot)
            _prune_empty(_videos_dir(test_id))
            return True
        return False
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("影片檔案暫時無法刪除（可能正在播放）：%s", path)
    _clear_job(test_id, slot)
    _prune_empty(_videos_dir(test_id))
    return not path.exists()


def purge(test_id: str) -> None:
    """Delete every video for a test (used when the whole session is removed)."""
    directory = _videos_dir(test_id)
    if directory.is_dir():
        shutil.rmtree(directory, ignore_errors=True)


def _prune_empty(directory: Path) -> None:
    try:
        if directory.is_dir() and not any(directory.iterdir()):
            directory.rmdir()
    except OSError:
        pass
