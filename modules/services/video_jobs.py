"""Bounded video analysis queue for the single Waitress process."""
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
    error: str | None = None
    finished_at: float | None = None

    def snapshot(self):
        return {"id": self.id, "state": self.state, "stage": self.stage, "error": self.error}


def claim(session_id):
    """Reserve a test while a write or background transcode is in flight."""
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
                max_workers=int(os.getenv("VIDEO_ANALYSIS_WORKERS", "1")), thread_name_prefix="video-analysis")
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
    def stage(value):
        with _lock:
            job.stage = value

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
            job.finished_at = time.monotonic()
            del _busy[job.session_id]


def status(session_id, kind, job_id):
    with _lock:
        _prune_finished()
        job = _jobs.get(job_id)
        if job and (job.session_id, job.kind) == (session_id, kind):
            return job.snapshot()
