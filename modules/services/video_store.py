from __future__ import annotations
import hashlib
import json
import logging
import re
import shutil
import subprocess
import time
import unicodedata
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from uuid import uuid4
from pathlib import Path
from modules.services.analysis_cache import session_directory
from modules.services import video_jobs


def _write_analysis_json(target: Path, value: dict) -> None:
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


@lru_cache(maxsize=12)
def _read_analysis_json(path: Path, mtime_ns: int, size: int) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_saved(path: Path) -> dict:
    stat = path.stat()
    return _read_analysis_json(path, stat.st_mtime_ns, stat.st_size)
from modules.services import video_transcode

logger = logging.getLogger(__name__)

SLOTS = ("video1", "video2")
SLOT_LABELS = {"video1": "攝影機 1", "video2": "攝影機 2"}
ALLOWED_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-transcode")
_PROCESS_ID = uuid4().hex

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


def _metadata_path(test_id: str, slot: str) -> Path:
    return _videos_dir(test_id) / f"{slot}.capture.json"


def capture_metadata(test_id: str, slot: str) -> dict:
    path = _slot_path(test_id, slot)
    if path is None:
        return {}
    try:
        metadata = json.loads(_metadata_path(test_id, slot).read_text(encoding="utf-8"))
        return metadata if metadata.get("source_name") == path.name else {}
    except (OSError, ValueError):
        return {}


def save_cycle_report(test_id: str, slot: str, report: dict) -> None:
    path = _slot_path(test_id, slot)
    if path is None:
        return
    target = _videos_dir(test_id) / f"{slot}.cycle-report.json"
    _write_analysis_json(target, {"source_name": path.name, "report": report})


def _current_report(report):
    """Drop EMG results made before cycles were measured in crank degrees.

    Older reports used time-based cycle percent; keeping their cycles and
    alignment lets them be recomputed in about a second without pose tracking.
    """
    settings = (report or {}).get("settings") or {} if isinstance(report, dict) else {}
    if isinstance(report, dict) and report.get("profiles") and (
            settings.get("angle_unit") != "deg" or settings.get("version", 1) < 3):
        return {key: report[key] for key in ("video", "alignment") if key in report} | {"stale": True}
    return report


def load_cycle_report(test_id: str) -> dict | None:
    newest: tuple[float, dict] | None = None
    for slot in SLOTS:
        path = _slot_path(test_id, slot)
        if path is None:
            continue
        try:
            report_path = _videos_dir(test_id) / f"{slot}.cycle-report.json"
            data = _read_saved(report_path)
            if data.get("source_name") == path.name:
                candidate = (report_path.stat().st_mtime, _current_report(data.get("report")))
                # Only finished EMG analyses; a slot may hold just its video cycles.
                if (isinstance(candidate[1], dict) and candidate[1].get("profiles")
                        and (newest is None or candidate[0] > newest[0])):
                    newest = candidate
        except (OSError, ValueError):
            continue
    return newest[1] if newest else None


def save_video_analysis(test_id: str, slot: str, result: dict) -> None:
    """Keep the last pose/cycle analysis of a camera so the page can show it again."""
    path = _slot_path(test_id, slot)
    if path is None:
        return
    target = _videos_dir(test_id) / f"{slot}.video-analysis.json"
    stored_result = {key: value for key, value in result.items() if key != "roi"}
    _write_analysis_json(target, {"source_name": path.name, "saved_at": time.time(), "result": stored_result})


def load_video_analysis(test_id: str, slot: str) -> dict | None:
    """The saved analysis of one camera with its save time, if it still matches the stored video."""
    path = _slot_path(test_id, slot)
    if path is None:
        return None
    try:
        data = _read_saved(_videos_dir(test_id) / f"{slot}.video-analysis.json")
    except (OSError, ValueError):
        return None
    result = data.get("result")
    if data.get("source_name") != path.name or not isinstance(result, dict):
        return None
    return {key: value for key, value in result.items() if key != "roi"} | {"saved_at": data.get("saved_at")}


def load_slot_cycle_report(test_id: str, slot: str) -> dict | None:
    """The saved cycle report of one camera, if it still matches the stored video."""
    path = _slot_path(test_id, slot)
    if path is None:
        return None
    try:
        data = _read_saved(_videos_dir(test_id) / f"{slot}.cycle-report.json")
    except (OSError, ValueError):
        return None
    report = _current_report(data.get("report"))
    return report if data.get("source_name") == path.name and isinstance(report, dict) else None


_CREATION_TIME = re.compile(r"^\s*creation_time\s*:\s*(\S+)\s*$", re.MULTILINE)


def _original_creation_time(source: Path) -> float | None:
    """Read creation time from the original container before transcode.

    Uses ``ffmpeg -i`` (header dump on stderr) because the bundled
    imageio-ffmpeg build ships without ffprobe. Only a coarse fallback for
    EMG alignment: cameras usually store whole seconds of their own clock.
    """
    ffmpeg = video_transcode.find_ffmpeg()
    if not ffmpeg:
        return None
    try:
        process = subprocess.run([ffmpeg, "-hide_banner", "-i", str(source)], capture_output=True,
                                 text=True, encoding="utf-8", errors="replace", timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    for value in _CREATION_TIME.findall(process.stderr or ""):
        try:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            continue
        if instant.tzinfo is not None and instant.year > 1971:
            return instant.astimezone(timezone.utc).timestamp()
    return None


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
    stem = Path(filename or "").name
    stem = unicodedata.normalize("NFC", Path(stem).stem)
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem)
    stem = re.sub(r"\s+", " ", stem).strip(" .")
    return stem[:100] or "video"


def _slot_path(test_id: str, slot: str) -> Path | None:
    if slot not in SLOTS:
        return None
    directory = _videos_dir(test_id)
    if not directory.is_dir():
        return None
    for path in sorted(directory.glob(f"{slot}.*.mp4")):
        # ``{slot}.skeleton.*`` is the burned-skeleton analysis clip (and its raw
        # temp), not the source recording — it must never be mistaken for the
        # playable original.
        tail = _display_name(path, slot).lower()
        if path.is_file() and not tail.startswith("skeleton.") and not tail.endswith((".source.mp4", ".tmp.mp4")):
            return path
    return None


def _display_name(path: Path, slot: str) -> str:
    name = path.name
    prefix = f"{slot}."
    return name[len(prefix):] if name.startswith(prefix) else name


def get_web_path(test_id: str, slot: str) -> Path | None:
    return _slot_path(test_id, slot)


def skeleton_path(test_id: str, slot: str, revision: str | None = None) -> Path:
    """Target path for the burned-skeleton clip (may not exist yet)."""
    name = f"{slot}.skeleton.{revision}.mp4" if revision else f"{slot}.skeleton.mp4"
    return _videos_dir(test_id) / name


def get_skeleton_path(test_id: str, slot: str, revision: str | None = None) -> Path | None:
    """The stored skeleton clip, if this camera still has its analysed video."""
    if _slot_path(test_id, slot) is None:
        return None
    if revision is not None and not re.fullmatch(r"[0-9a-f]{32}", revision):
        return None
    path = skeleton_path(test_id, slot, revision)
    return path if path.is_file() else None


def has_skeleton(test_id: str, slot: str) -> bool:
    return get_skeleton_path(test_id, slot) is not None


def skeleton_version(test_id: str, slot: str) -> int | None:
    """A token that changes whenever the skeleton clip is re-rendered.

    Used as a cache-busting query on the skeleton URL so a re-analysis plays the
    new clip instead of the browser's cached copy. Returns the file's mtime in
    nanoseconds, or ``None`` when there is no skeleton yet.
    """
    path = get_skeleton_path(test_id, slot)
    if path is None:
        return None
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return None


def clear_skeleton(test_id: str, slot: str) -> None:
    for path in _videos_dir(test_id).glob(f"{slot}.skeleton*.mp4"):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            logger.warning("無法移除正在使用的骨架影片：%s", path.name)


def prune_skeletons(test_id: str, slot: str, *, keep: set[str | None]) -> None:
    names = {skeleton_path(test_id, slot, revision).name for revision in keep}
    for path in _videos_dir(test_id).glob(f"{slot}.skeleton*.mp4"):
        if path.name not in names:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.info("骨架影片仍在播放，稍後清理：%s", path.name)


def _analysis_clips_dir(test_id: str) -> Path:
    return _videos_dir(test_id) / ".clips"


def make_analysis_clip(test_id: str, slot: str, start_s: float, end_s: float) -> str:
    """Create or reuse a clip bounded by two verified pedal-cycle landmarks."""
    source = _slot_path(test_id, slot)
    if source is None:
        raise ValueError("找不到可分析的影片。")
    stat = source.stat()
    key = f"{source.name}:{stat.st_size}:{stat.st_mtime_ns}:{start_s:.3f}:{end_s:.3f}"
    clip_id = f"{stat.st_mtime_ns:x}-{hashlib.sha256(key.encode('utf-8')).hexdigest()[:16]}"
    destination = _analysis_clips_dir(test_id) / f"{slot}-{clip_id}.mp4"
    if not destination.is_file():
        video_transcode.make_trimmed_clip(source, destination, start_s, end_s)
    _clear_analysis_clips(test_id, slot, keep=destination)
    return clip_id


def get_analysis_clip_path(test_id: str, slot: str, clip_id: str) -> Path | None:
    source = _slot_path(test_id, slot)
    if (source is None or not re.fullmatch(r"[0-9a-f]+-[0-9a-f]{16}", clip_id)
            or clip_id.split("-", 1)[0] != f"{source.stat().st_mtime_ns:x}"):
        return None
    path = _analysis_clips_dir(test_id) / f"{slot}-{clip_id}.mp4"
    return path if path.is_file() else None


def _clear_analysis_clips(test_id: str, slot: str, *, keep: Path | None = None) -> None:
    directory = _analysis_clips_dir(test_id)
    if directory.is_dir():
        for path in directory.glob(f"{slot}-*.mp4"):
            if path == keep:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError:
                logger.warning("無法移除舊分析影片：%s", path)
        _prune_empty(directory)


def has_video(test_id: str, slot: str) -> bool:
    return _slot_path(test_id, slot) is not None


def download_name(test_id: str, slot: str) -> str:
    path = _slot_path(test_id, slot)
    return _display_name(path, slot) if path else f"{slot}.mp4"


def slot_status(test_id: str, slot: str) -> dict | None:
    if slot not in SLOTS:
        return None
    job = _read_job(test_id, slot)
    if job and job.get("state") == STATE_PROCESSING:
        if job.get("process_id") == _PROCESS_ID:
            return {"slot": slot, "label": SLOT_LABELS[slot], "state": STATE_PROCESSING,
                    "name": job.get("name", ""), "size": 0}
        job = {**job, "state": STATE_ERROR, "message": "伺服器已重啟，請重新上傳影片。"}
    path = _slot_path(test_id, slot)
    if path:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return None
        return {"slot": slot, "label": SLOT_LABELS[slot], "state": STATE_READY,
                "name": _display_name(path, slot), "size": size}
    if job and job.get("state") in (STATE_PROCESSING, STATE_ERROR):
        return {"slot": slot, "label": SLOT_LABELS[slot],
                "state": job["state"], "name": job.get("name", ""),
                "size": 0, "message": job.get("message", "")}
    return None


def present(test_id: str) -> dict[str, dict]:
    found: dict[str, dict] = {}
    for slot in SLOTS:
        status = slot_status(test_id, slot)
        if status:
            found[slot] = status
    return found


def save_upload(test_id: str, slot: str, file_storage) -> dict:
    release = video_jobs.claim(test_id)
    try:
        return _queue_upload(test_id, slot, file_storage, release)
    except Exception:
        release()
        raise


def _queue_upload(test_id: str, slot: str, file_storage, release) -> dict:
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
    source = incoming / f"{slot}.{stem}.{int(time.time()*1000):x}{suffix}"
    display = _display_name(web, slot)
    file_storage.save(str(source))
    _write_job(test_id, slot, state=STATE_PROCESSING, name=display, process_id=_PROCESS_ID)
    future = _EXECUTOR.submit(_transcode_job, test_id, slot, source, web)
    future.add_done_callback(lambda _: release())
    logger.info("queued transcode %s for %s (%s)", web.name, test_id, slot)
    return {"slot": slot, "label": SLOT_LABELS[slot],
            "name": display, "state": STATE_PROCESSING, "size": 0}


def _transcode_job(test_id: str, slot: str, source: Path, web: Path) -> None:
    try:
        creation_epoch_s = _original_creation_time(source)
        video_transcode.make_web_playable(source, web)
    except Exception as exc:  # noqa: BLE001 - surface any failure to the user
        logger.exception("背景轉碼失敗 %s (%s)", test_id, slot)
        _write_job(test_id, slot, state=STATE_ERROR,
                   name=_display_name(web, slot), message=str(exc))
        return
    finally:
        source.unlink(missing_ok=True)
        _prune_empty(_incoming_dir(test_id))
    # Drop any previous file for this slot that has a different name.
    _clear_analysis_clips(test_id, slot)
    for old in web.parent.glob(f"{slot}.*.mp4"):
        if old != web and old.is_file():
            try:
                old.unlink()
            except OSError:
                logger.warning("舊影片檔暫時無法刪除：%s", old)
    _metadata_path(test_id, slot).write_text(json.dumps({
        "source_name": web.name, "creation_epoch_s": creation_epoch_s,
    }), encoding="utf-8")
    # A new recording (even with the same file name) invalidates every saved analysis.
    (_videos_dir(test_id) / f"{slot}.cycle-report.json").unlink(missing_ok=True)
    (_videos_dir(test_id) / f"{slot}.video-analysis.json").unlink(missing_ok=True)
    clear_skeleton(test_id, slot)
    _clear_job(test_id, slot)
    logger.info("stored video %s for %s (%s)", web.name, test_id, slot)


def delete(test_id: str, slot: str) -> bool:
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
        _clear_analysis_clips(test_id, slot)
        path.unlink(missing_ok=True)
        _metadata_path(test_id, slot).unlink(missing_ok=True)
        (_videos_dir(test_id) / f"{slot}.cycle-report.json").unlink(missing_ok=True)
        (_videos_dir(test_id) / f"{slot}.video-analysis.json").unlink(missing_ok=True)
        clear_skeleton(test_id, slot)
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
