"""PostgreSQL 連線池；with connect() 正常離開時自動 commit，發生例外時 rollback。"""
from __future__ import annotations

import atexit
import os
import threading

import psycopg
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


def server_versions() -> tuple[str, str | None]:
    """PostgreSQL 與 TimescaleDB 的版本；另開連線且只等兩秒，資料庫沒開時頁面才不會卡住。"""
    with psycopg.connect(**{**_connection_settings(), "connect_timeout": 2}) as conn, conn.cursor() as cur:
        cur.execute("SHOW server_version")
        server = cur.fetchone()[0].split()[0]
        cur.execute("SELECT extversion FROM pg_extension WHERE extname = 'timescaledb'")
        row = cur.fetchone()
        return server, row[0] if row else None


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
