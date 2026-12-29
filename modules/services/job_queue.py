"""Redis 工作佇列：網站送出作業，由另外執行的 worker.py 逐件處理。

作業狀態、進度與 worker 心跳都放在 Redis，網站重新啟動後仍可繼續查詢。
worker 沒有啟動時作業保留待處理；Redis 無法連線時拒絕新作業，避免重啟遺失。
"""
from __future__ import annotations

import json
import logging
import os
import time
from uuid import uuid4

import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

logger = logging.getLogger(__name__)

PREFIX = "emg-cycling:"
QUEUE = PREFIX + "queue"        # 等待中的作業編號
ACTIVE = PREFIX + "active"      # 測試編號 → 尚未結束的作業編號
WORKERS = PREFIX + "workers"    # worker 編號 → 最後心跳時間
HISTORY = PREFIX + "history"    # 作業編號 → 送出時間，供系統狀態頁列出最近的作業
ALIVE_SECONDS = 30
KEEP_SECONDS = 7 * 86400       # 已結束的作業保留多久
RETRY_SECONDS = 10
KNOWN_SECONDS = 900             # Redis 連不上時，仍視為處理中的最長時間

# 只有狀態符合預期時才更新，避免網站與 worker 同時改到同一件作業。
_CHANGE_STATE = """
if redis.call('HGET', KEYS[1], 'state') ~= ARGV[1] then return 0 end
if ARGV[2] ~= '' and redis.call('HGET', KEYS[1], 'worker') ~= ARGV[2] then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV, 3))
return 1
"""

# 結果與解除占用一次完成；中途斷線時不會只做一半，讓測試一直被占用。
_FINISH = """
if redis.call('HGET', KEYS[1], 'state') ~= ARGV[1] then return 0 end
if ARGV[5] ~= '' and redis.call('HGET', KEYS[1], 'worker') ~= ARGV[5] then return 0 end
redis.call('HSET', KEYS[1], unpack(ARGV, 6))
redis.call('EXPIRE', KEYS[1], ARGV[4])
redis.call('LREM', KEYS[2], 0, ARGV[2])
if redis.call('HGET', KEYS[3], ARGV[3]) == ARGV[2] then redis.call('HDEL', KEYS[3], ARGV[3]) end
return 1
"""

_RECOVER = """
if redis.call('HGET', KEYS[3], ARGV[2]) ~= ARGV[1] then return 0 end
local state = redis.call('HGET', KEYS[1], 'state')
if state == 'running' then
    local owner = redis.call('HGET', KEYS[1], 'worker') or ''
    local last = redis.call('ZSCORE', KEYS[4], owner)
    if last and tonumber(last) > tonumber(ARGV[3]) then return 0 end
    redis.call('HSET', KEYS[1], 'state', 'queued', 'stage', 'queued',
        'progress', 0, 'worker', '', 'error', '', 'started_at', '')
elseif state ~= 'queued' then return 0 end
if not redis.call('LPOS', KEYS[2], ARGV[1]) then redis.call('LPUSH', KEYS[2], ARGV[1]) end
return 1
"""

_client: redis.Redis | None = None
_waiting_client: redis.Redis | None = None
_down_until = 0.0
_known: dict[str, tuple[float, dict]] = {}   # 測試編號 →（最後確認時間, 作業），Redis 斷線時使用


def _new_client(timeout: float) -> redis.Redis:
    """REDIS_URL 設為空字串時停用 Redis。"""
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0").strip()
    if not url:
        raise redis.ConnectionError("REDIS_URL 未設定。")
    # 套件預設會重試十次，Redis 沒開時網頁會卡住十幾秒，所以關閉自動重試。
    return redis.Redis.from_url(url, decode_responses=True, socket_connect_timeout=.5, socket_timeout=timeout,
                                retry=Retry(NoBackoff(), 0))


def connect() -> redis.Redis:
    global _client
    if _client is None:
        _client = _new_client(1.5)
    return _client


def _job_key(job_id: str) -> str:
    return f"{PREFIX}job:{job_id}"


def _guard(action, fallback):
    """網站端的操作：Redis 連不上時回傳替代值，並在短時間內不再重試，頁面才不會變慢。"""
    global _down_until
    if time.monotonic() < _down_until:
        return fallback
    try:
        return action(connect())
    except redis.RedisError as exc:
        _down_until = time.monotonic() + RETRY_SECONDS
        logger.warning("Redis 無法使用，暫時無法存取分析佇列：%s", exc)
        return fallback


def _change(client, job_id: str, expected: str, _worker: str = "", **fields) -> bool:
    values = [str(item) for pair in fields.items() for item in pair]
    return bool(client.eval(_CHANGE_STATE, 1, _job_key(job_id), expected, _worker, *values))


def _worker_alive(client) -> bool:
    return client.zcount(WORKERS, time.time() - ALIVE_SECONDS, "+inf") > 0


def _finish(client, job: dict, expected: str, error: str | None, worker: str = "") -> bool:
    """結束作業並解除這筆測試的占用；結果保留七天供網頁查詢。"""
    fields = ["state", "error" if error else "done", "error", error or "", "finished_at", time.time()]
    if not error:
        fields += ["progress", "100"]
    return bool(client.eval(_FINISH, 3, _job_key(job["id"]), QUEUE, ACTIVE,
                            expected, job["id"], job["session_id"], KEEP_SECONDS, worker, *fields))


def _read(client, job_id: str) -> dict | None:
    """查詢不修改作業；中斷的作業交由 worker 恢復，避免瀏覽頁面使作業失敗。"""
    job = client.hgetall(_job_key(job_id))
    if not job:
        return None
    return job or None


def snapshot(job: dict) -> dict:
    return {"id": job["id"], "state": job["state"], "stage": job["stage"],
            "progress": int(job["progress"]), "error": job["error"] or None,
            "executor": "worker", "worker_accepted": bool(job.get("worker"))}


# ── 網站端 ────────────────────────────────────────────────────

def _remember(session_id: str, job: dict | None) -> None:
    if job:
        _known[session_id] = (time.monotonic(), job)
    else:
        _known.pop(session_id, None)


def _recall(session_id: str) -> dict | None:
    """Redis 連不上時，最近確認過仍在處理的作業；避免誤以為已經結束而重複處理。"""
    seen, job = _known.get(session_id, (0.0, None))
    return job if job and time.monotonic() - seen < KNOWN_SECONDS else None


def available() -> bool:
    return _guard(_worker_alive, False)


def active(session_id: str) -> dict | None:
    """這筆測試正在等待或執行的作業。"""
    def find(client):
        job_id = client.hget(ACTIVE, session_id)
        job = _read(client, job_id) if job_id else None
        if job and job["state"] in {"queued", "running"}:
            _remember(session_id, job)
            return job
        if job_id:
            client.hdel(ACTIVE, session_id)
        _remember(session_id, None)
        return None
    return _guard(find, _recall(session_id))


def active_count() -> int:
    return _guard(lambda client: client.hlen(ACTIVE), 0)


def submit(session_id: str, kind: str, parameters: tuple) -> dict | None:
    """持久儲存作業；worker 尚未啟動也可排隊，Redis 斷線時回傳 None。"""
    job = {"id": uuid4().hex, "session_id": session_id, "kind": kind, "parameters": json.dumps(parameters),
           "state": "queued", "stage": "queued", "progress": 0, "error": "", "worker": "", "attempts": 0,
           "created_at": time.time()}

    def send(client):
        with client.pipeline() as pipe:
            pipe.hset(_job_key(job["id"]), mapping=job)
            pipe.hset(ACTIVE, session_id, job["id"])
            pipe.lpush(QUEUE, job["id"])
            pipe.zadd(HISTORY, {job["id"]: job["created_at"]})
            pipe.zremrangebyscore(HISTORY, "-inf", job["created_at"] - KEEP_SECONDS)
            pipe.execute()
        _remember(session_id, job)
        return snapshot(job)
    return _guard(send, None)


def status(session_id: str, kind: str, job_id: str) -> dict | None:
    """作業目前的狀態；Redis 短暫斷線時回傳最後已知的進度，讓網頁繼續等待。"""
    def find(client):
        found = _read(client, job_id)
        if found and found["session_id"] == session_id:
            _remember(session_id, found if found["state"] in {"queued", "running"} else None)
        return found
    known = _recall(session_id)
    job = _guard(find, known if known and known["id"] == job_id else None)
    return snapshot(job) if job and (job["session_id"], job["kind"]) == (session_id, kind) else None


def overview() -> dict | None:
    """Redis 版本、等待件數與各 worker 距離最後心跳的秒數；Redis 連不上時回傳 None。"""
    def read(client):
        now = time.time()
        beats = client.zrangebyscore(WORKERS, now - ALIVE_SECONDS, "+inf", withscores=True)
        return {"version": client.info("server").get("redis_version"), "waiting": client.llen(QUEUE),
                "workers": [max(0, now - last) for _, last in beats]}
    return _guard(read, None)


def recent(limit: int) -> list[dict]:
    """最近送出的作業，新的在前；只讀取，不改變作業狀態。"""
    def read(client):
        with client.pipeline() as pipe:
            for job_id in client.zrevrange(HISTORY, 0, limit - 1):
                pipe.hgetall(_job_key(job_id))
            return [job for job in pipe.execute() if job]
    return _guard(read, [])


def same_job(job: dict, kind: str, parameters: tuple) -> bool:
    return job["kind"] == kind and json.loads(job["parameters"]) == json.loads(json.dumps(parameters))


# ── worker 端 ─────────────────────────────────────────────────

def beat(worker_id: str) -> None:
    now = time.time()
    with connect().pipeline() as pipe:
        pipe.zadd(WORKERS, {worker_id: now})
        pipe.zremrangebyscore(WORKERS, "-inf", now - 86400)
        pipe.execute()


def leave(worker_id: str) -> None:
    connect().zrem(WORKERS, worker_id)


def recover() -> None:
    """原子接回已停止的 worker 作業；服務中斷不算分析錯誤。"""
    client = connect()
    for session_id, job_id in client.hgetall(ACTIVE).items():
        client.eval(_RECOVER, 4, _job_key(job_id), QUEUE, ACTIVE, WORKERS,
                    job_id, session_id, time.time() - ALIVE_SECONDS)


def take(worker_id: str, timeout: int = 5) -> dict | None:
    """取出下一件作業；等待逾時或作業已被取消時回傳 None。"""
    global _waiting_client
    if _waiting_client is None:
        _waiting_client = _new_client(timeout + 5)
    item = _waiting_client.brpop(QUEUE, timeout=timeout)
    if not item:
        return None
    client = connect()
    job = client.hgetall(_job_key(item[1]))
    if not job or not _change(client, job["id"], "queued", state="running", worker=worker_id,
                              attempts=int(job["attempts"]) + 1, started_at=time.time()):
        return None
    return {**job, "worker": worker_id, "parameters": json.loads(job["parameters"])}


def report_progress(job: dict, stage: str, progress: int) -> None:
    """更新進度；連線短暫中斷不影響正在執行的分析。"""
    try:
        _change(connect(), job["id"], "running", _worker=job["worker"], stage=stage, progress=progress)
    except redis.RedisError as exc:
        logger.warning("無法更新作業進度：%s", exc)


def complete(job: dict, error: str | None) -> None:
    """記錄結果；Redis 斷線時持續重試到成功，否則這筆測試會一直被視為處理中。"""
    while True:
        try:
            _finish(connect(), job, "running", error, worker=job["worker"])
            return
        except redis.RedisError as exc:
            logger.warning("無法記錄作業結果，稍後重試：%s", exc)
            time.sleep(5)
