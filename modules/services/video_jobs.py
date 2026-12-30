from __future__ import annotations

import json
import logging
import os
from contextlib import contextmanager
from threading import Lock

from modules.services import job_queue

logger = logging.getLogger(__name__)
_lock = Lock()
_busy = {}
_handlers = {}

# 各階段在整體進度中的起點與長度（百分比）。
STAGES = {"pose": (0, 65), "render": (65, 25), "transcode": (90, 0), "emg": (94, 0), "muscle": (96, 0), "pdf": (98, 0)}


class BusyError(ValueError):
    pass


class QueueFullError(ValueError):
    pass


class QueueUnavailableError(ValueError):
    pass


def handler(name):
    """登記作業的執行函式；參數為測試編號、作業種類、進度回報函式，以及送出時的其餘參數。"""
    def register(function):
        _handlers[name] = function
        return function
    return register


def stage_progress(stage, fraction, current):
    """換算整體進度；進度只會往前，完成前最多 99。"""
    start, span = STAGES.get(stage, (0, 0))
    if fraction is None:
        return max(current, start)
    return max(current, min(99, int(start + span * max(0, min(1, fraction)))))


def perform(session_id, kind, parameters, stage):
    """執行作業；成功時回傳 None，失敗時回傳要顯示給使用者的原因。"""
    name, *arguments = parameters
    try:
        _handlers[name](session_id, kind, stage, *arguments)
    except ValueError as exc:
        return str(exc)
    except Exception:
        logger.exception("Background job failed for %s (%s)", session_id, kind)
        return "分析失敗，請查看伺服器紀錄。"
    return None


def claim(session_id):
    """占用這筆測試，回傳釋放函式；已被占用時丟出 BusyError。"""
    token = object()
    with _lock:
        if session_id in _busy or job_queue.active(session_id):
            raise BusyError("這筆測試正在處理影片或更新資料，請稍後再試。")
        _busy[session_id] = token

    def release():
        with _lock:
            if _busy.get(session_id) is token:
                del _busy[session_id]
    return release


@contextmanager
def edit(session_id):
    """修改測試資料期間占用該測試，避免與影片作業互相覆蓋。"""
    release = claim(session_id)
    try:
        yield
    finally:
        release()


def enqueue(session_id, kind, parameters):
    """送出作業；parameters 的第一項是 handler 名稱。相同作業已在執行時回傳現有的那一件。"""
    with _lock:
        existing = _busy.get(session_id)
        queued = job_queue.active(session_id)
        if queued and job_queue.same_job(queued, kind, parameters):
            return job_queue.status(session_id, kind, queued["id"]) or job_queue.snapshot(queued)
        if existing is not None or queued:
            raise BusyError("這筆測試已有分析作業正在執行，請等它完成。")
        waiting = job_queue.active_count()
        if waiting >= int(os.getenv("VIDEO_ANALYSIS_CAPACITY", "8")):
            raise QueueFullError("分析佇列已滿，請稍後再試。")
        submitted = job_queue.submit(session_id, kind, parameters)
        if submitted:
            return submitted
        raise QueueUnavailableError("分析佇列暫時無法連線，請稍後重新送出。")


def recent(limit=100):
    """最近送出的 Redis 作業，新的在前。"""
    jobs = []
    for job in job_queue.recent(limit):
        times = {key: float(job[key]) if job.get(key) else None for key in ("created_at", "started_at", "finished_at")}
        jobs.append({**job_queue.snapshot(job), "session_id": job["session_id"], "kind": job["kind"],
                     "name": json.loads(job["parameters"])[0], **times})
    return sorted(jobs, key=lambda job: job["created_at"] or 0, reverse=True)[:limit]


def status(session_id, kind, job_id):
    return job_queue.status(session_id, kind, job_id)


def active_job(session_id):
    """供新開啟的頁面接續顯示伺服器上已有的作業。"""
    job = job_queue.active(session_id)
    return {**job_queue.snapshot(job), "kind": job["kind"]} if job else None
