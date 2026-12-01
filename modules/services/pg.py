"""PostgreSQL + TimescaleDB 連線（Model B 重構用，與 SQL Server 的 database.py 並存）。

設定從專案根目錄 ``.env`` 讀取，未設定時預設連到本機 TimescaleDB 容器
（docker-compose.yml 內的 timescaledb，127.0.0.1:5432，資料庫 emg）。

可在 .env 覆寫：
    PG_HOST=127.0.0.1
    PG_PORT=5432
    PG_NAME=emg_cycling
    PG_USER=postgres
    PG_PASSWORD=...

公開 API：``connect()``、``transaction()``、``ROOT``。
"""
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
    """讀取並快取 PostgreSQL 連線參數（只讀一次 .env）。

    以 dict 傳給 ``psycopg.connect(**params)``，由 psycopg 正確處理含空白／特殊
    字元的密碼（不自行拼接連線字串）。
    """
    global _params
    if _params is None:
        with _lock:
            if _params is None:
                load_dotenv(ROOT / ".env", override=False)
                password = os.getenv("PG_PASSWORD")
                if password is None:
                    # 本機開發容器的預設密碼；正式環境務必在 .env 設定 PG_PASSWORD，
                    # 並改用權限受限的應用帳號（非 postgres 超級使用者）。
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
    """開一條 PostgreSQL 連線（呼叫端負責在 with 區塊內使用）。"""
    return psycopg.connect(**_load_params())


@contextmanager
def transaction() -> Iterator["psycopg.Connection"]:
    """交易範圍：正常結束 commit，例外時 rollback，最後關閉連線。"""
    connection = connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()
