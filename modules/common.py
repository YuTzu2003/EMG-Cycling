"""各模組共用的小工具：路徑、時區、數值清理與顯示格式。"""
from __future__ import annotations

import hashlib
import math
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
LOCAL_TIMEZONE = ZoneInfo("Asia/Taipei")

# 收集端以 1925.93 Hz 標示 EMG 時間，但感測器實際每秒送出 2000 點，標示的時間會長約 3.9%。
EMG_LABELLED_HZ = 1925.926
EMG_ACTUAL_HZ = 2000.0


def emg_time_scale(labelled_hz) -> float:
    """標示的 EMG 時間要乘上多少才等於實際秒數；其他取樣率視為正確。"""
    rate = finite(labelled_hz)
    return EMG_LABELLED_HZ / EMG_ACTUAL_HZ if rate and abs(rate - EMG_LABELLED_HZ) <= 1 else 1.0


# 同一規則的 SQL 寫法；查詢內 session 的別名必須是 s。
EMG_TIME_SCALE_SQL = (f"(CASE WHEN abs(s.sample_rate_hz - {EMG_LABELLED_HZ}) <= 1 "
                      f"THEN {EMG_LABELLED_HZ / EMG_ACTUAL_HZ:.6f} ELSE 1 END)")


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
