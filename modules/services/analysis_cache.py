"""On-disk cache for expensive, reproducible per-test analysis results."""
from __future__ import annotations

import hashlib
import os
import pickle
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# One folder per test holds everything about it: the raw CSVs at the top, a
# ``videos/`` subfolder, and a ``cache/`` subfolder for these regenerable
# pickles. Keeping the disposable cache in its own subfolder means invalidating
# it can never touch the irreplaceable raw data or the uploaded videos.
SESSIONS_ROOT = ROOT / "data" / "sessions"
ANGLE_CACHE_VERSION = 1


def session_directory(test_id: str) -> Path:
    """Return a test's own folder ``data/sessions/<test_id>/``.

    ``test_id`` is the human-readable ``capture_id``; it is used directly as the
    folder name (as the raw-file store already does) but guarded so a crafted
    identifier can never escape the sessions root.
    """
    root = SESSIONS_ROOT.resolve()
    directory = (SESSIONS_ROOT / test_id).resolve()
    if directory.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    return directory


def _cache_directory(test_id: str) -> Path:
    """The disposable analysis-cache subfolder for a test."""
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
