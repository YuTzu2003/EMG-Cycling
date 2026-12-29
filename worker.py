"""背景分析程式：從 Redis 佇列取出影片分析與肌群報告，一次處理一件。

執行方式：python worker.py（按 Ctrl+C 停止）。重啟後接回佇列中未完成的作業。
"""
import logging
import os
import threading
import time
from uuid import uuid4

import redis
from dotenv import load_dotenv

from modules.common import ROOT

load_dotenv(ROOT / ".env", override=False)

from modules.services import job_queue, video_jobs  # noqa: E402  需先載入 .env

logger = logging.getLogger("worker")


def keep_alive(worker_id: str) -> None:
    while True:
        try:
            job_queue.beat(worker_id)
        except redis.RedisError as exc:
            logger.warning("Redis 連線中斷，稍後重試：%s", exc)
        time.sleep(5)


def run(job: dict) -> None:
    progress, last_sent, last_stage = 0, 0.0, ""

    def stage(name, fraction=None):
        nonlocal progress, last_sent, last_stage
        progress = video_jobs.stage_progress(name, fraction, progress)
        if name != last_stage or time.monotonic() - last_sent >= .5:
            last_sent, last_stage = time.monotonic(), name
            job_queue.report_progress(job, name, progress)

    logger.info("開始 %s：%s", job["parameters"][0], job["session_id"])
    started = time.monotonic()
    error = video_jobs.perform(job["session_id"], job["kind"], tuple(job["parameters"]), stage)
    job_queue.complete(job, error)
    logger.info("%s %s：%s（%.0f 秒）", "失敗" if error else "完成", job["parameters"][0],
                error or job["session_id"], time.monotonic() - started)


def main() -> None:
    logging.basicConfig(level=os.getenv("WEB_LOG_LEVEL", "INFO").upper(),
                        format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
    worker_id = uuid4().hex
    import modules.blueprints  # noqa: F401  載入後各分析模組才會登記作業的執行函式
    threading.Thread(target=keep_alive, args=(worker_id,), daemon=True).start()
    logger.info("背景分析程式已啟動，等待作業。")
    try:
        while True:
            try:
                job_queue.recover()
                job = job_queue.take(worker_id)
            except redis.RedisError as exc:
                logger.warning("Redis 無法使用，稍後重試：%s", exc)
                time.sleep(5)
                continue
            if job:
                run(job)
    except KeyboardInterrupt:
        pass
    finally:
        try:
            job_queue.leave(worker_id)
        except redis.RedisError:
            pass


if __name__ == "__main__":
    main()
