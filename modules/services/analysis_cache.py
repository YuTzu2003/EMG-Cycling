from __future__ import annotations
import hashlib
import os
import pickle
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SESSIONS_ROOT = ROOT / "data" / "sessions"
ANGLE_CACHE_VERSION = 1


def session_directory(test_id: str) -> Path:
    root = SESSIONS_ROOT.resolve()
    directory = (SESSIONS_ROOT / test_id).resolve()
    if directory.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    return directory


def _cache_directory(test_id: str) -> Path:
    return session_directory(test_id) / "cache"


def _key(settings: object) -> str:
    values = asdict(settings) if hasattr(settings, "__dataclass_fields__") else repr(settings)
    return hashlib.sha256(repr((ANGLE_CACHE_VERSION, values)).encode("utf-8")).hexdigest()


def load_angle(test_id: str, settings: object):
    try:
        path = _cache_directory(test_id) / f"angle-{_key(settings)}.pickle"
        with path.open("rb") as source:
            return pickle.load(source)
    except (OSError, EOFError, pickle.UnpicklingError, AttributeError, ImportError, ValueError):
        return None


def save_angle(test_id: str, settings: object, result: dict) -> None:
    directory = _cache_directory(test_id)
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"angle-{_key(settings)}.pickle"
    temporary = path.with_suffix(".tmp")
    try:
        with temporary.open("wb") as destination:
            pickle.dump(result, destination, protocol=pickle.HIGHEST_PROTOCOL)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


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
