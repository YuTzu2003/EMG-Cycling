from __future__ import annotations
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

SESSIONS_ROOT = ROOT / "data" / "sessions"


def session_directory(test_id: str) -> Path:
    root = SESSIONS_ROOT.resolve()
    directory = (SESSIONS_ROOT / test_id).resolve()
    if directory.parent != root:
        raise ValueError("The test identifier is not a valid folder name.")
    return directory


def _cache_directory(test_id: str) -> Path:
    return session_directory(test_id) / "cache"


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
