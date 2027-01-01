"""Job queue and cache on Redis.

Redis holds what must be fast and may be lost: the queue (a list), live
progress (a hash per job), the worker heartbeat and cached viewer data.
PostgreSQL keeps the durable job record."""
import json
import time
import uuid

import redis

import config
from . import db

P = config.REDIS_PREFIX
QUEUE = P + "jobs"
_r = None


def r():
    global _r
    if _r is None:
        _r = redis.Redis.from_url(config.REDIS_URL, decode_responses=True, socket_timeout=30,
                                 socket_connect_timeout=5)
    return _r


def enqueue(kind, upload_id=None, record_id=None, params=None):
    jid = uuid.uuid4().hex[:12]
    db.ex("INSERT INTO job (id, kind, upload_id, record_id, params) VALUES (%s,%s,%s,%s,%s)",
          (jid, kind, upload_id, record_id, json.dumps(params or {})))
    r().lpush(QUEUE, jid)
    return jid


def progress(jid, fraction, message):
    """Live progress: Redis every call, PostgreSQL too (cheap, a few per job)."""
    try:
        r().hset(P + "job:" + jid, mapping={"progress": fraction, "message": message, "ts": time.time()})
        r().expire(P + "job:" + jid, 86400)
    except redis.RedisError:
        pass
    db.ex("UPDATE job SET progress=%s, message=%s WHERE id=%s", (fraction, message, jid))


def live(jid):
    try:
        return r().hgetall(P + "job:" + jid)
    except redis.RedisError:
        return {}


def heartbeat():
    r().set(P + "worker:heartbeat", time.time(), ex=15)


def worker_alive():
    try:
        return r().get(P + "worker:heartbeat") is not None
    except redis.RedisError:
        return False


def redis_ok():
    try:
        return r().ping()
    except redis.RedisError:
        return False


def cache_get(key):
    try:
        v = r().get(P + "cache:" + key)
        return json.loads(v) if v else None
    except redis.RedisError:
        return None


def cache_set(key, value):
    try:
        r().set(P + "cache:" + key, json.dumps(value), ex=config.CACHE_TTL_S)
    except redis.RedisError:
        pass


def cache_clear(record_id):
    try:
        for k in r().scan_iter(f"{P}cache:{record_id}:*"):
            r().delete(k)
    except redis.RedisError:
        pass
