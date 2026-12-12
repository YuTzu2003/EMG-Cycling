from __future__ import annotations
import atexit
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from dotenv import load_dotenv
import psycopg
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parents[2]

_lock = threading.Lock()
_params: dict | None = None
_pool_lock = threading.Lock()
_pool: ConnectionPool | None = None

def _load_params() -> dict:
    global _params
    if _params is None:
        with _lock:
            if _params is None:
                load_dotenv(ROOT / ".env", override=False)
                password = os.getenv("PG_PASSWORD")
                if password is None:
                    password = "Postgres123456"
                _params = {
                    "host": os.getenv("PG_HOST", "127.0.0.1"),
                    "port": int(os.getenv("PG_PORT", "5432")),
                    "dbname": os.getenv("PG_NAME", "emg_cycling"),
                    "user": os.getenv("PG_USER", "postgres"),
                    "password": password,
                }
    return _params


def connect():
    """Borrow a connection, returning it to the pool at the end of the context."""
    global _pool
    if _pool is None:
        with _pool_lock:
            if _pool is None:
                _pool = ConnectionPool(kwargs={**_load_params(), "connect_timeout": 5},
                                       min_size=1, max_size=int(os.getenv("PG_POOL_SIZE", "12")),
                                       timeout=10, open=True)
                atexit.register(_pool.close)
    return _pool.connection()


@contextmanager
def transaction() -> Iterator["psycopg.Connection"]:
    with connect() as connection:
        yield connection
