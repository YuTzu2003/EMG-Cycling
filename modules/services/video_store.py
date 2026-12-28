"""影片檔案庫：每筆測試兩個攝影機欄位，影片與其分析結果（JSON）都放在 videos 資料夾。"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from uuid import uuid4

from modules.services import video_jobs, video_transcode
from modules.services.analysis_cache import session_directory

logger = logging.getLogger(__name__)

SLOTS = {"video1": "側面", "video2": "正面"}


def view_slots(test_id: str, statuses: dict | None = None) -> dict[str, str]:
    """既有影片以分析結果或檔名識別視角；新測試沿用固定上傳欄位。"""
    found = latest_video_analysis(test_id)
    if found:
        side, result = found
        front = (result.get("front") or {}).get("slot")
        if side in SLOTS and front in SLOTS and side != front:
            return {side: "側面", front: "正面"}
    statuses = statuses if statuses is not None else present(test_id)
    for slot, status in statuses.items():
        name = status.get("name", "")
        if slot in SLOTS and ("側面" in name or "正面" in name):
            other = next(key for key in SLOTS if key != slot)
            return {slot: "側面", other: "正面"} if "側面" in name else {other: "側面", slot: "正面"}
    return dict(SLOTS)
CYCLE_REPORT_VERSION = 5
ALLOWED_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
_CREATION_TIME = re.compile(r"^\s*creation_time\s*:\s*(\S+)\s*$", re.MULTILINE)
_EXECUTOR = ThreadPoolExecutor(max_workers=2, thread_name_prefix="video-transcode")
_PROCESS_ID = uuid4().hex


# ── 檔案位置 ──────────────────────────────────────────────────

def _videos_dir(test_id: str) -> Path:
    return session_directory(test_id) / "videos"


def _display_name(path: Path, slot: str) -> str:
    return path.name.removeprefix(f"{slot}.")


def get_web_path(test_id: str, slot: str) -> Path | None:
    """此欄位目前的影片；骨架影片與轉檔中的暫存檔不算。"""
    if slot not in SLOTS:
        return None
    for path in sorted(_videos_dir(test_id).glob(f"{slot}.*.mp4")):
        name = _display_name(path, slot).lower()
        if path.is_file() and not name.startswith("skeleton.") and not name.endswith((".source.mp4", ".tmp.mp4")):
            return path
    return None


def has_video(test_id: str, slot: str) -> bool:
    return get_web_path(test_id, slot) is not None


def download_name(test_id: str, slot: str) -> str:
    path = get_web_path(test_id, slot)
    return _display_name(path, slot) if path else f"{slot}.mp4"


def _remove(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        logger.warning("檔案使用中，暫時無法刪除：%s", path)


def _prune_empty(directory: Path) -> None:
    try:
        directory.rmdir()
    except OSError:
        pass


# ── 影片旁的 JSON（拍攝資訊、週期報告、影片分析）───────────────
# 每份 JSON 都記錄所屬影片檔名；影片更換後，舊的分析會自動視為不存在。

def _sidecar(test_id: str, slot: str, name: str) -> Path:
    return _videos_dir(test_id) / f"{slot}.{name}.json"


def _write_json(target: Path, value: dict) -> None:
    temporary = target.with_name(f".{target.name}.{uuid4().hex}.tmp")
    try:
        temporary.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


@lru_cache(maxsize=12)
def _read_json(path: Path, mtime_ns: int, size: int) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _save_sidecar(test_id: str, slot: str, name: str, **content) -> None:
    video = get_web_path(test_id, slot)
    if video is not None:
        _write_json(_sidecar(test_id, slot, name), {"source_name": video.name, **content})


def _load_sidecar(test_id: str, slot: str, name: str) -> dict:
    video = get_web_path(test_id, slot)
    if video is None:
        return {}
    path = _sidecar(test_id, slot, name)
    try:
        stat = path.stat()
        data = _read_json(path, stat.st_mtime_ns, stat.st_size)
    except (OSError, ValueError):
        return {}
    return data if data.get("source_name") == video.name else {}


def save_video_analysis(test_id: str, slot: str, result: dict) -> None:
    _save_sidecar(test_id, slot, "video-analysis", saved_at=time.time(), result=result)


def load_video_analysis(test_id: str, slot: str) -> dict | None:
    data = _load_sidecar(test_id, slot, "video-analysis")
    result = data.get("result")
    return {**result, "saved_at": data.get("saved_at")} if isinstance(result, dict) else None


def latest_video_analysis(test_id: str) -> tuple[str, dict] | None:
    """最近一次影片分析的（側面影片欄位, 結果）。"""
    saved = [(slot, result) for slot in SLOTS if (result := load_video_analysis(test_id, slot))]
    return max(saved, key=lambda item: item[1]["saved_at"] or 0) if saved else None


def save_cycle_report(test_id: str, slot: str, report: dict) -> None:
    _save_sidecar(test_id, slot, "cycle-report", report=report)


def load_slot_cycle_report(test_id: str, slot: str) -> dict | None:
    """舊版算法的報告只保留影片週期與對齊結果並標記 stale，由背景作業重新計算。"""
    report = _load_sidecar(test_id, slot, "cycle-report").get("report")
    if not isinstance(report, dict):
        return None
    settings = report.get("settings") or {}
    if report.get("profiles") and (settings.get("angle_unit") != "deg"
                                   or settings.get("version", 1) < CYCLE_REPORT_VERSION):
        return {key: report[key] for key in ("video", "alignment", "emg_sha256") if key in report} | {"stale": True}
    return report


def load_cycle_report(test_id: str) -> dict | None:
    """兩台攝影機中最近完成的週期報告。"""
    reports = []
    for slot in SLOTS:
        report = load_slot_cycle_report(test_id, slot)
        if not report or not report.get("profiles"):
            continue
        try:
            reports.append((_sidecar(test_id, slot, "cycle-report").stat().st_mtime, report))
        except OSError:  # 讀取期間影片被刪除或更換
            continue
    return max(reports, key=lambda item: item[0])[1] if reports else None


# ── 骨架影片 ──────────────────────────────────────────────────

def skeleton_path(test_id: str, slot: str, revision: str | None = None) -> Path:
    name = f"{slot}.skeleton.{revision}.mp4" if revision else f"{slot}.skeleton.mp4"
    return _videos_dir(test_id) / name


def get_skeleton_path(test_id: str, slot: str, revision: str | None = None) -> Path | None:
    if not has_video(test_id, slot) or revision is not None and not re.fullmatch(r"[0-9a-f]{32}", revision):
        return None
    path = skeleton_path(test_id, slot, revision)
    return path if path.is_file() else None


def prune_skeletons(test_id: str, slot: str, *, keep: set[str | None] = frozenset()) -> None:
    names = {skeleton_path(test_id, slot, revision).name for revision in keep}
    for path in _videos_dir(test_id).glob(f"{slot}.skeleton*.mp4"):
        if path.name not in names:
            _remove(path)


# ── 上傳、背景轉檔與狀態 ──────────────────────────────────────

def _write_job(test_id: str, slot: str, **fields) -> None:
    path = _sidecar(test_id, slot, "job")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({**fields, "updated": time.time()}, ensure_ascii=False), encoding="utf-8")
    except OSError:
        logger.warning("無法寫入轉碼狀態檔：%s", path)


def _read_job(test_id: str, slot: str) -> dict:
    try:
        return json.loads(_sidecar(test_id, slot, "job").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def slot_status(test_id: str, slot: str) -> dict | None:
    """欄位狀態：processing／ready／error；伺服器重啟後，未完成的轉檔改列為失敗。"""
    def status(state: str, name: str, **extra) -> dict:
        return {"slot": slot, "label": SLOTS[slot], "state": state, "name": name, "size": 0, **extra}

    job = _read_job(test_id, slot)
    state, name, message = job.get("state"), job.get("name", ""), job.get("message", "")
    if state == "processing":
        if job.get("process_id") == _PROCESS_ID:
            return status("processing", name)
        state, message = "error", "伺服器已重啟，請重新上傳影片。"
    path = get_web_path(test_id, slot)
    if path:
        try:
            return status("ready", _display_name(path, slot), size=path.stat().st_size)
        except FileNotFoundError:
            return None
    return status("error", name, message=message) if state == "error" else None


def present(test_id: str) -> dict[str, dict]:
    return {slot: status for slot in SLOTS if (status := slot_status(test_id, slot))}


def _safe_stem(filename: str) -> str:
    stem = unicodedata.normalize("NFC", Path(filename).stem)
    stem = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", stem)
    return re.sub(r"\s+", " ", stem).strip(" .")[:100] or "video"


def save_upload(test_id: str, slot: str, file) -> dict:
    """先存下原始檔就回應使用者，轉檔在背景進行；轉檔結束前鎖住這筆測試的其他影片作業。"""
    return save_uploads(test_id, {slot: file})[0]


def save_uploads(test_id: str, uploads: dict, *, release=None) -> list[dict]:
    """兩個視角共用一次測試鎖，全部存好後依序在背景轉檔。"""
    labels = view_slots(test_id)
    release = release or video_jobs.claim(test_id)
    prepared = []
    incoming_files = []
    try:
        if any(slot not in SLOTS or Path(file.filename).suffix.lower() not in ALLOWED_SUFFIXES
               for slot, file in uploads.items()):
            raise ValueError("影片格式不支援，請上傳 MP4／MOV 等常見影片檔。")
        for slot, file in uploads.items():
            suffix = Path(file.filename).suffix.lower()
            web = _videos_dir(test_id) / f"{slot}.{_safe_stem(file.filename)}.mp4"
            incoming = web.parent / ".incoming"
            incoming.mkdir(parents=True, exist_ok=True)
            source = incoming / f"{web.stem}.{uuid4().hex}{suffix}"
            incoming_files.append(source)
            file.save(str(source))
            prepared.append((slot, source, web))
        for slot, source, web in prepared:
            _write_job(test_id, slot, state="processing", name=_display_name(web, slot), process_id=_PROCESS_ID)
        _EXECUTOR.submit(_transcode_uploads, test_id, prepared).add_done_callback(lambda _: release())
    except Exception:
        for source in incoming_files:
            source.unlink(missing_ok=True)
        release()
        raise
    return [{"label": labels[slot], "name": _display_name(web, slot)} for slot, source, web in prepared]


def _transcode_uploads(test_id: str, prepared: list) -> None:
    for slot, source, web in prepared:
        _transcode_job(test_id, slot, source, web)


def _original_creation_time(source: Path) -> float | None:
    """影片內嵌的拍攝時間，用來與 EMG 的電腦時鐘對齊；轉檔後會遺失，所以先讀出來。"""
    for value in _CREATION_TIME.findall(video_transcode.describe(source)):
        try:
            instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            continue
        if instant.tzinfo is not None and instant.year > 1971:
            return instant.astimezone(timezone.utc).timestamp()
    return None


def clear_results(test_id: str, slot: str) -> None:
    """清除屬於舊影片的分析結果、骨架影片，以及舊版留下的裁切片段。"""
    for name in ("cycle-report", "video-analysis"):
        _sidecar(test_id, slot, name).unlink(missing_ok=True)
    prune_skeletons(test_id, slot)
    clips = _videos_dir(test_id) / ".clips"
    for path in clips.glob(f"{slot}-*.mp4"):
        _remove(path)
    _prune_empty(clips)


def _transcode_job(test_id: str, slot: str, source: Path, web: Path) -> None:
    try:
        creation_epoch_s = _original_creation_time(source)
        video_transcode.make_web_playable(source, web)
    except Exception as exc:
        logger.exception("背景轉碼失敗 %s (%s)", test_id, slot)
        _write_job(test_id, slot, state="error", name=_display_name(web, slot), message=str(exc))
        return
    finally:
        source.unlink(missing_ok=True)
        _prune_empty(source.parent)
    for old in web.parent.glob(f"{slot}.*.mp4"):
        if old != web:
            _remove(old)
    _write_json(_sidecar(test_id, slot, "capture"), {"source_name": web.name, "creation_epoch_s": creation_epoch_s})
    clear_results(test_id, slot)
    _sidecar(test_id, slot, "job").unlink(missing_ok=True)
    logger.info("stored video %s for %s (%s)", web.name, test_id, slot)


def delete(test_id: str, slot: str) -> bool:
    path, job = get_web_path(test_id, slot), _sidecar(test_id, slot, "job")
    if path is None and not job.is_file():
        return False
    if path is not None:
        try:
            path.unlink(missing_ok=True)
            _sidecar(test_id, slot, "capture").unlink(missing_ok=True)
            clear_results(test_id, slot)
        except OSError:
            logger.warning("影片檔案暫時無法刪除（可能正在播放）：%s", path)
    job.unlink(missing_ok=True)
    _prune_empty(_videos_dir(test_id))
    return path is None or not path.exists()
