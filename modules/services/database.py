"""SQL Server connectivity shared by website Blueprints.

A small thread-safe connection pool backs ``connect()`` and ``transaction()``
so the website does not re-read ``.env`` and re-open a SQL Server connection
(TCP handshake + login) on every query. Connection settings are parsed from
``.env`` once and cached. ``connect()`` hands out a connection that returns to
the pool when its ``with`` block (or ``transaction()``) exits, instead of
closing. The public API — ``connect``, ``transaction`` and ``ROOT`` — is
unchanged, and callers still ``db.cursor()`` / ``db.commit()`` as before.

Pool size is ``DB_POOL_SIZE`` (default 5). Set it to ``0`` to disable pooling
and open a fresh connection per call, matching the original behaviour.
"""
from __future__ import annotations

import os
import queue
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[2]

_lock = threading.Lock()
_config: dict | None = None
_pool: "queue.Queue | None" = None


def _load_config() -> dict:
    """Read SQL Server settings from ``.env`` once and cache them."""
    global _config, _pool
    if _config is None:
        with _lock:
            if _config is None:
                load_dotenv(ROOT / ".env", override=False)
                password = os.getenv("DB_PASSWORD", "")
                if not password:
                    raise ValueError("請在 .env 設定 DB_PASSWORD。")
                server = os.getenv("DB_SERVER", "127.0.0.1,1433")
                host, separator, port_text = server.rpartition(",")
                host, port = (host, int(port_text)) if separator and port_text.isdecimal() else (server, 1433)
                try:
                    pool_size = max(0, int(os.getenv("DB_POOL_SIZE", "5")))
                except ValueError:
                    pool_size = 5
                _pool = queue.Queue(maxsize=pool_size) if pool_size else None
                _config = {
                    "server": host,
                    "port": port,
                    "user": os.getenv("DB_USER", "Rehab-User"),
                    "password": password,
                    "database": os.getenv("DB_NAME", "RehabPatients-ylh"),
                }
    return _config


def _open_raw():
    """Open a brand-new pymssql connection from the cached settings."""
    import pymssql

    cfg = _load_config()
    return pymssql.connect(server=cfg["server"], port=cfg["port"], user=cfg["user"],
                           password=cfg["password"], database=cfg["database"],
                           login_timeout=5, timeout=30)


def _safe_close(raw) -> None:
    try:
        raw.close()
    except Exception:
        pass


def _alive(raw) -> bool:
    """Cheap round-trip to confirm a pooled connection is still usable."""
    try:
        cursor = raw.cursor()
        cursor.execute("SELECT 1")
        cursor.fetchall()
        return True
    except Exception:
        return False


def _acquire():
    """Return a live raw connection, reusing a pooled one when available."""
    _load_config()
    if _pool is not None:
        while True:
            try:
                raw = _pool.get_nowait()
            except queue.Empty:
                break
            if _alive(raw):
                return raw
            _safe_close(raw)
    return _open_raw()


def _release(raw) -> None:
    """Return a connection to the pool after discarding any open transaction."""
    if raw is None:
        return
    if _pool is None:
        _safe_close(raw)
        return
    try:
        raw.rollback()  # clear any uncommitted or implicit (read) transaction
    except Exception:
        _safe_close(raw)
        return
    try:
        _pool.put_nowait(raw)
    except queue.Full:
        _safe_close(raw)


class _PooledConnection:
    """Delegates to a pymssql connection but returns it to the pool on close.

    Everything except ``close`` and the context-manager protocol is forwarded
    to the underlying connection, so ``cursor()``, ``commit()`` and
    ``rollback()`` behave exactly as before.
    """

    __slots__ = ("_raw",)

    def __init__(self, raw) -> None:
        object.__setattr__(self, "_raw", raw)

    def __getattr__(self, name):
        raw = object.__getattribute__(self, "_raw")
        if raw is None:
            raise RuntimeError("此資料庫連線已歸還連線池。")
        return getattr(raw, name)

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()
        return False

    def close(self) -> None:
        raw = object.__getattribute__(self, "_raw")
        if raw is not None:
            object.__setattr__(self, "_raw", None)
            _release(raw)


def connect() -> _PooledConnection:
    """Check a connection out of the pool (opening one if the pool is empty)."""
    return _PooledConnection(_acquire())


@contextmanager
def transaction() -> Iterator[object]:
    connection = connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
