"""分析結果快取：存在各測試資料夾的 cache 中，來源檔案改變時自動失效。"""
from __future__ import annotations
import gzip
import json
import logging
import re
from pathlib import Path
from threading import Lock
from uuid import uuid4

from modules.common import ROOT

SESSIONS_ROOT = ROOT / "data" / "sessions"
_locks = [Lock() for _ in range(32)]
logger = logging.getLogger(__name__)


def session_directory(test_id: str) -> Path:
    """測試資料夾路徑；拒絕會跳出 data/sessions 的編號。"""
    root = SESSIONS_ROOT.resolve()
    directory = (SESSIONS_ROOT / test_id).resolve()
    if directory.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    return directory


def _cache_directory(test_id: str) -> Path:
    return session_directory(test_id) / "cache"


def _cached_result(test_id: str, signature: str, compute, name: str, cacheable) -> dict:
    """簽章相同就讀檔，否則重新計算並以「暫存檔改名」寫入，避免留下不完整的檔案。"""
    directory = _cache_directory(test_id)
    target = directory / f"{name}.json.gz"
    with _locks[hash(test_id) % len(_locks)]:
        try:
            with gzip.open(target, "rt", encoding="utf-8") as stream:
                cached = json.load(stream)
            if cached["signature"] == signature:
                return cached["result"]
        except (OSError, ValueError, KeyError, EOFError):
            pass

        result = compute()
        if not cacheable(result):
            return result
        temporary = directory / f".{name}-{uuid4().hex}.tmp"
        try:
            directory.mkdir(parents=True, exist_ok=True)
            with gzip.open(temporary, "wt", compresslevel=3, encoding="utf-8") as stream:
                json.dump({"signature": signature, "result": result}, stream, ensure_ascii=False)
            temporary.replace(target)
        except OSError:
            logger.warning("Unable to store %s cache for %s", name, test_id, exc_info=True)
        finally:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                logger.warning("Unable to remove temporary cache file %s", temporary.name)
        return result


def emg_features(test_id: str, signature: str, compute) -> dict:
    return _cached_result(test_id, signature, compute, "emg-features", lambda result: not result.get("fatigue_error"))


def emg_waveforms(test_id: str, signature: str, compute) -> dict:
    return _cached_result(test_id, signature, compute, "emg-waveforms", bool)


def emg_playback(test_id: str, signature: str, compute) -> dict:
    return _cached_result(test_id, signature, compute, "emg-playback", bool)


def chart_data(test_id: str, name: str, signature: str, compute) -> dict:
    """統一保存圖表數據；名稱由伺服器指定，參數改變時覆寫同一份快取。"""
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,63}", name):
        raise ValueError("Invalid chart cache name.")
    return _cached_result(test_id, signature, compute, f"chart-{name}", lambda result: result is not None)


def video_signature(test_id: str) -> list:
    """影片只記錄路徑與版本；不讀取或複製 MP4 內容到數據快取。"""
    directory = session_directory(test_id) / "videos"
    versions = []
    for path in sorted(directory.glob("video*.*")):
        if path.suffix.lower() not in {".json", ".mp4"}:
            continue
        try:
            stat = path.stat()
        except FileNotFoundError:
            continue
        versions.append([path.name, stat.st_mtime_ns, stat.st_size])
    return versions


def invalidate(test_id: str) -> None:
    try:
        directory = _cache_directory(test_id)
    except ValueError:
        return
    if not directory.is_dir():
        return
    for entry in directory.iterdir():
        if entry.is_file():
            entry.unlink(missing_ok=True)
    try:
        directory.rmdir()
    except OSError:
        pass
