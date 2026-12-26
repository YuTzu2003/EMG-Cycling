"""背景作業佇列：同一筆測試一次只處理一件。

worker.py 執行中時，作業交給 Redis 佇列；否則在網站內以執行緒處理，狀態保存在記憶體。
"""
from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from uuid import uuid4

from modules.services import job_queue

logger = logging.getLogger(__name__)
_lock = Lock()
_executor = None
_busy = {}
_jobs = {}
_handlers = {}

# 各階段在整體進度中的起點與長度（百分比）。
STAGES = {"pose": (0, 65), "render": (65, 25), "transcode": (90, 0), "emg": (94, 0), "muscle": (96, 0), "pdf": (98, 0)}


class BusyError(ValueError):
    pass


class QueueFullError(ValueError):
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


@dataclass
class Job:
    session_id: str
    kind: str
    parameters: tuple
    id: str = field(default_factory=lambda: uuid4().hex)
    state: str = "queued"
    stage: str = "queued"
    progress: int = 0
    error: str | None = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    finished_at: float | None = None

    def snapshot(self):
        return {"id": self.id, "state": self.state, "stage": self.stage, "progress": self.progress, "error": self.error}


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


def _prune_finished():
    now = time.time()
    for job_id, job in list(_jobs.items()):
        if job.finished_at is not None and now - job.finished_at >= job_queue.KEEP_SECONDS:
            del _jobs[job_id]


def enqueue(session_id, kind, parameters):
    """送出作業；parameters 的第一項是 handler 名稱。相同作業已在執行時回傳現有的那一件。"""
    global _executor
    with _lock:
        _prune_finished()
        existing = _busy.get(session_id)
        if isinstance(existing, Job) and (existing.kind, existing.parameters) == (kind, parameters):
            return existing.snapshot()
        queued = job_queue.active(session_id)
        if queued and job_queue.same_job(queued, kind, parameters):
            return job_queue.status(session_id, kind, queued["id"]) or job_queue.snapshot(queued)
        if existing is not None or queued:
            raise BusyError("這筆測試已有分析作業正在執行，請等它完成。")
        waiting = sum(isinstance(value, Job) for value in _busy.values()) + job_queue.active_count()
        if waiting >= int(os.getenv("VIDEO_ANALYSIS_CAPACITY", "8")):
            raise QueueFullError("分析佇列已滿，請稍後再試。")
        if job_queue.available():
            submitted = job_queue.submit(session_id, kind, parameters)
            if submitted:
                return submitted
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=int(os.getenv("VIDEO_ANALYSIS_WORKERS", "2")), thread_name_prefix="video-analysis")
        job = Job(session_id, kind, parameters)
        _busy[session_id] = job
        _jobs[job.id] = job
        try:
            _executor.submit(_run, job)
        except Exception:
            del _busy[session_id]
            del _jobs[job.id]
            raise
        return job.snapshot()


def _run(job):
    def stage(value, fraction=None):
        with _lock:
            job.stage = value
            job.progress = stage_progress(value, fraction, job.progress)

    with _lock:
        job.state = "running"
        job.started_at = time.time()
    error = "分析失敗，請查看伺服器紀錄。"
    try:
        error = perform(job.session_id, job.kind, job.parameters, stage)
    finally:
        with _lock:
            job.error = error
            job.state = "error" if error else "done"
            if not error:
                job.progress = 100
            job.finished_at = time.time()
            del _busy[job.session_id]


def recent(limit=100):
    """最近送出的作業，包含 Redis 佇列與網站內建佇列，新的在前。"""
    with _lock:
        _prune_finished()
        jobs = [{**job.snapshot(), "session_id": job.session_id, "name": job.parameters[0], "created_at": job.created_at,
                 "started_at": job.started_at, "finished_at": job.finished_at} for job in _jobs.values()]
    for job in job_queue.recent(limit):
        times = {key: float(job[key]) if job.get(key) else None for key in ("created_at", "started_at", "finished_at")}
        jobs.append({**job_queue.snapshot(job), "session_id": job["session_id"],
                     "name": json.loads(job["parameters"])[0], **times})
    return sorted(jobs, key=lambda job: job["created_at"] or 0, reverse=True)[:limit]


def status(session_id, kind, job_id):
    with _lock:
        _prune_finished()
        job = _jobs.get(job_id)
        if job:
            return job.snapshot() if (job.session_id, job.kind) == (session_id, kind) else None
    return job_queue.status(session_id, kind, job_id)
