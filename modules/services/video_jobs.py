"""影片背景作業佇列：同一筆測試一次只處理一件，狀態保存在記憶體。"""
from __future__ import annotations

import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from threading import Lock
from uuid import uuid4

logger = logging.getLogger(__name__)
_lock = Lock()
_executor = None
_busy = {}
_jobs = {}


class BusyError(ValueError):
    pass


class QueueFullError(ValueError):
    pass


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
    finished_at: float | None = None

    def snapshot(self):
        return {"id": self.id, "state": self.state, "stage": self.stage, "progress": self.progress, "error": self.error}


def claim(session_id):
    """占用這筆測試，回傳釋放函式；已被占用時丟出 BusyError。"""
    token = object()
    with _lock:
        if session_id in _busy:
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
    now = time.monotonic()
    for job_id, job in list(_jobs.items()):
        if job.finished_at is not None and now - job.finished_at >= 3600:
            del _jobs[job_id]


def enqueue(session_id, kind, parameters, work):
    """送出作業；相同作業已在執行時回傳現有的那一件。"""
    global _executor
    with _lock:
        _prune_finished()
        existing = _busy.get(session_id)
        if isinstance(existing, Job) and (existing.kind, existing.parameters) == (kind, parameters):
            return existing.snapshot()
        if existing is not None:
            raise BusyError("這筆測試已有影片作業正在執行，請等它完成。")
        if sum(isinstance(value, Job) for value in _busy.values()) >= int(os.getenv("VIDEO_ANALYSIS_CAPACITY", "8")):
            raise QueueFullError("影片分析佇列已滿，請稍後再試。")
        if _executor is None:
            _executor = ThreadPoolExecutor(
                max_workers=int(os.getenv("VIDEO_ANALYSIS_WORKERS", "2")), thread_name_prefix="video-analysis")
        job = Job(session_id, kind, parameters)
        _busy[session_id] = job
        _jobs[job.id] = job
        try:
            _executor.submit(_run, job, work)
        except Exception:
            del _busy[session_id]
            del _jobs[job.id]
            raise
        return job.snapshot()


def _run(job, work):
    def stage(value, fraction=None):
        with _lock:
            job.stage = value
            start, span = {"pose": (0, 65), "render": (65, 25), "transcode": (90, 0), "emg": (95, 0)}.get(value, (0, 0))
            if fraction is not None:
                job.progress = max(job.progress, min(99, int(start + span * max(0, min(1, fraction)))))
            else:
                job.progress = max(job.progress, start)

    with _lock:
        job.state = "running"
    error = None
    try:
        work(stage)
    except ValueError as exc:
        error = str(exc)
    except Exception:
        logger.exception("Video analysis failed for %s (%s)", job.session_id, job.kind)
        error = "影片處理失敗，請查看伺服器紀錄。"
    finally:
        with _lock:
            job.error = error
            job.state = "error" if error else "done"
            if not error:
                job.progress = 100
            job.finished_at = time.monotonic()
            del _busy[job.session_id]


def status(session_id, kind, job_id):
    with _lock:
        _prune_finished()
        job = _jobs.get(job_id)
        if job and (job.session_id, job.kind) == (session_id, kind):
            return job.snapshot()
