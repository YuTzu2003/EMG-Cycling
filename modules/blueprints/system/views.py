"""系統狀態：資料庫、Redis、背景分析程式的連線狀態與最近的分析作業。"""
from __future__ import annotations

import logging
import os
import shutil
import time
from datetime import datetime, timezone

import psycopg
from flask import Blueprint, render_template, request

from modules.common import ROOT, duration_label
from modules.services import job_queue, pg, video_jobs
from modules.services.video_transcode import find_ffmpeg

logger = logging.getLogger(__name__)
system_bp = Blueprint("system", __name__, url_prefix="/system", template_folder="templates")

RECENT_JOBS = 100
LOW_DISK_GB = 20
JOB_NAMES = {"pose": "影片分析", "restore": "重新產生骨架影片", "align": "影片與 EMG 重新對齊",
             "upgrade-emg": "更新影片與 EMG 分析", "muscle-report": "肌群報告"}
STAGE_NAMES = {"queued": "排隊中", "pose": "辨識姿勢", "render": "產生骨架影片", "transcode": "轉換影片格式",
               "emg": "計算 EMG", "muscle": "計算肌群", "pdf": "產生 PDF"}


def _database() -> list[dict]:
    try:
        server, timescale = pg.server_versions()
    except psycopg.Error as exc:
        logger.warning("資料庫無法連線：%s", exc)
        return [{"name": "PostgreSQL", "level": "bad", "state": "無法連線", "detail": "請確認 Docker 的 timescaledb 是否啟動"},
                {"name": "TimescaleDB", "level": "bad", "state": "無法連線", "detail": "—"}]
    return [{"name": "PostgreSQL", "level": "ok", "state": "已連線", "detail": f"版本 {server}"},
            {"name": "TimescaleDB", "level": "ok" if timescale else "bad", "state": "已啟用" if timescale else "未安裝",
             "detail": f"版本 {timescale}" if timescale else "—"}]


def _queue() -> list[dict]:
    in_website = "分析改由網站執行"
    queue = job_queue.overview()
    if queue is None:
        off = not os.getenv("REDIS_URL", "default").strip()
        return [{"name": "Redis", "level": "warn", "state": "已停用" if off else "無法連線", "detail": in_website},
                {"name": "背景分析程式", "level": "warn", "state": "未使用", "detail": in_website}]
    workers = queue["workers"]
    return [{"name": "Redis", "level": "ok", "state": "已連線", "detail": f"版本 {queue['version']}"},
            {"name": "背景分析程式", "level": "ok", "state": "執行中",
             "detail": f"{len(workers)} 個，{min(workers):.0f} 秒前回報"} if workers else
            {"name": "背景分析程式", "level": "warn", "state": "未啟動", "detail": in_website}]


def _host() -> list[dict]:
    ready = bool(find_ffmpeg())
    disk = shutil.disk_usage(ROOT)
    free_gb = disk.free / 1024 ** 3
    return [{"name": "FFmpeg", "level": "ok" if ready else "bad", "state": "可使用" if ready else "找不到",
             "detail": "影片轉檔與讀取"},
            {"name": "儲存空間", "level": "ok" if free_gb >= LOW_DISK_GB else "warn", "state": f"剩餘 {free_gb:,.0f} GB",
             "detail": f"共 {disk.total / 1024 ** 3:,.0f} GB"}]


def _tests(session_ids: list[str]) -> dict[str, dict]:
    if not session_ids:
        return {}
    try:
        with pg.connect() as conn, conn.cursor() as cur:
            cur.execute("""SELECT s.capture_id, COALESCE(NULLIF(p.name, ''), p.patient_id), s.action_type, s.started_at
                           FROM session s JOIN patient p ON p.patient_id = s.patient_id
                           WHERE s.capture_id = ANY(%s)""", (session_ids,))
            return {row[0]: {"patient": row[1], "item": row[2], "started_at": row[3]} for row in cur.fetchall()}
    except psycopg.Error as exc:
        logger.warning("無法讀取作業的測試名稱：%s", exc)
        return {}


def _jobs(database_ready: bool) -> list[dict]:
    rows = video_jobs.recent(RECENT_JOBS)
    tests = _tests(sorted({row["session_id"] for row in rows})) if database_ready else {}
    now = time.time()
    for row in rows:
        started, finished = row["started_at"], row["finished_at"]
        row["test"] = tests.get(row["session_id"])
        row["label"] = JOB_NAMES.get(row["name"], row["name"])
        row["stage_label"] = STAGE_NAMES.get(row["stage"], "處理中")
        row["sent_at"] = datetime.fromtimestamp(row["created_at"], timezone.utc) if row["created_at"] else None
        row["took"] = duration_label((finished or now) - started, "—") if started else "—"
    return rows


@system_bp.get("/")
def status():
    """整頁或只有內容區塊（part=1，供頁面定時更新）。"""
    database = _database()
    queue = _queue()
    ready = database[0]["level"] == "ok"
    jobs = _jobs(ready)
    counts = {state: sum(job["state"] == state for job in jobs) for state in ("queued", "running", "done", "error")}
    template = "system_status_body.html" if request.args.get("part") else "system_status.html"
    return render_template(template, services=[*database, *queue, *_host()], jobs=jobs, counts=counts,
                           database_ready=ready), 200, {"Cache-Control": "no-store"}
