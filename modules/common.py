"""各模組共用的小工具：路徑、時區、數值清理與顯示格式。"""
from __future__ import annotations

import hashlib
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
LOCAL_TIMEZONE = ZoneInfo("Asia/Taipei")


def finite(value) -> float | None:
    """轉成有限浮點數；空值、非數字、NaN 與無限大一律回傳 None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def rows_as_dicts(cursor) -> list[dict]:
    columns = [column[0] for column in cursor.description]
    return [dict(zip(columns, row)) for row in cursor.fetchall()]


def format_local_time(value: datetime | str | None, empty: str = "",
                      pattern: str = "%Y-%m-%d %H:%M:%S") -> str:
    """以台灣時間顯示；沒有時區的時間視為台灣當地時間。"""
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return empty
    if not isinstance(value, datetime):
        return empty
    local = (value.replace(tzinfo=LOCAL_TIMEZONE) if value.tzinfo is None
             else value.astimezone(LOCAL_TIMEZONE))
    return local.strftime(pattern)


def duration_label(value, empty: str = "未記錄") -> str:
    seconds = finite(value)
    if seconds is None or seconds < 0:
        return empty
    minutes, seconds = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    if hours:
        return f"{hours} 小時 {minutes:02d} 分 {seconds:02d} 秒"
    if minutes:
        return f"{minutes} 分 {seconds:02d} 秒"
    return f"{seconds} 秒"
