from __future__ import annotations
import gzip
import json
import logging
from pathlib import Path
from threading import Lock
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[2]

SESSIONS_ROOT = ROOT / "data" / "sessions"
_locks = [Lock() for _ in range(32)]
logger = logging.getLogger(__name__)


def session_directory(test_id: str) -> Path:
    root = SESSIONS_ROOT.resolve()
    directory = (SESSIONS_ROOT / test_id).resolve()
    if directory.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    return directory


def _cache_directory(test_id: str) -> Path:
    return session_directory(test_id) / "cache"


def _cached_result(test_id: str, signature: str, compute, name: str, cacheable) -> dict:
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
            directory.mkdir(exist_ok=True)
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
    """Share and retain the last successful EMG feature calculation per test."""
    return _cached_result(test_id, signature, compute, "emg-features", lambda result: not result.get("fatigue_error"))


def emg_waveforms(test_id: str, signature: str, compute) -> dict:
    """Cache reduced raw waveforms for the EMG overview."""
    return _cached_result(test_id, signature, compute, "emg-waveforms", bool)


def invalidate(test_id: str) -> None:
    """Drop a test's analysis cache only — raw CSVs and videos are untouched."""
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
