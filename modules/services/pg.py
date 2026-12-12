"""PostgreSQL 連線池；with connect() 正常離開時自動 commit，發生例外時 rollback。"""
from __future__ import annotations

import atexit
import os
import threading

from dotenv import load_dotenv
from psycopg_pool import ConnectionPool

from modules.common import ROOT

_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None


def _connection_settings() -> dict:
    load_dotenv(ROOT / ".env", override=False)
    return {"host": os.getenv("PG_HOST", "127.0.0.1"), "port": int(os.getenv("PG_PORT", "5432")),
            "dbname": os.getenv("PG_NAME", "emg_cycling"), "user": os.getenv("PG_USER", "postgres"),
            "password": os.getenv("PG_PASSWORD", "Postgres123456"), "connect_timeout": 5}


def connect():
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(kwargs=_connection_settings(),
                                       min_size=1, max_size=int(os.getenv("PG_POOL_SIZE", "12")),
                                       timeout=10, open=True)
                atexit.register(_pool.close)
    return _pool.connection()
