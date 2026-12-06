from __future__ import annotations
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator
from dotenv import load_dotenv
import psycopg

ROOT = Path(__file__).resolve().parents[2]

_lock = threading.Lock()
_params: dict | None = None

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


def connect() -> "psycopg.Connection":
    return psycopg.connect(**_load_params())


@contextmanager
def transaction() -> Iterator["psycopg.Connection"]:
    connection = connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
