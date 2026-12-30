from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
from contextlib import contextmanager
from threading import Event, Thread
from uuid import uuid4

import redis

from modules.common import ROOT
from modules.services import job_queue

logger = logging.getLogger(__name__)


class WorkerProcess:
    def __init__(self, output):
        self.output = output
        self.process = None
        self.worker_id = None
        self.stopped = Event()

    def ensure_running(self):
        if self.stopped.is_set():
            return
        if self.process is not None and self.process.poll() is None:
            return
        if self.process is None and job_queue.available():
            return
        if self.process is not None:
            self.forget_heartbeat()
        self.worker_id = uuid4().hex
        options = {"creationflags": subprocess.CREATE_NO_WINDOW} if os.name == "nt" else {"start_new_session": True}
        self.process = subprocess.Popen(
            [sys.executable, str(ROOT / "worker.py")], cwd=ROOT,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1", "EMG_MANAGED_WORKER_ID": self.worker_id},
            stdin=subprocess.DEVNULL, stdout=self.output, stderr=subprocess.STDOUT, **options)
        logger.info("已啟動分析 worker（PID %s），紀錄：logs/worker.log", self.process.pid)

    def monitor(self):
        while not self.stopped.wait(5):
            try:
                self.ensure_running()
            except OSError:
                logger.exception("分析 worker 啟動失敗，稍後自動重試")

    def stop(self):
        self.stopped.set()
        if self.process is None:
            return
        if self.process.poll() is None:
            if os.name == "nt":
                subprocess.run(["taskkill", "/PID", str(self.process.pid), "/T", "/F"],
                               stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                               creationflags=subprocess.CREATE_NO_WINDOW, check=False)
            else:
                try:
                    os.killpg(self.process.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            self.process.wait(timeout=10)
        self.forget_heartbeat()

    def forget_heartbeat(self):
        try:
            job_queue.leave(self.worker_id)
        except redis.RedisError:
            logger.warning("無法清除已停止 worker 的心跳，將自動到期")


@contextmanager
def managed_worker():
    log = ROOT / "logs" / "worker.log"
    log.parent.mkdir(exist_ok=True)
    with log.open("a", encoding="utf-8") as output:
        worker = WorkerProcess(output)
        thread = Thread(target=worker.monitor, daemon=True, name="analysis-worker-monitor")
        try:
            worker.ensure_running()
        except OSError:
            logger.exception("分析 worker 啟動失敗，稍後自動重試")
        thread.start()
        try:
            yield
        finally:
            worker.stopped.set()
            thread.join()
            worker.stop()
