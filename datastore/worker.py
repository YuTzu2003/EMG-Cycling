"""Background worker.  Start it with:  python worker.py
Takes jobs from the Redis list (BRPOP) one at a time. Plain loop, no fork: runs on Windows."""
import sys
import threading
import time
import traceback

import redis

from datastore import db, jobs, pipeline, report as muscle_report


def beat():
    while True:
        try:
            jobs.heartbeat()
        except redis.RedisError:
            pass
        time.sleep(5)


def run(jid):
    job = db.q1("SELECT * FROM job WHERE id=%s", (jid,))
    if not job or job["status"] not in ("queued",):
        return
    db.ex("UPDATE job SET status='running', started_at=now() WHERE id=%s", (jid,))
    last = [0.0]

    def report(fraction, message):
        if time.time() - last[0] > 0.5 or fraction >= 1:      # at most two updates a second
            last[0] = time.time()
            jobs.progress(jid, round(float(fraction), 3), message)

    try:
        if job["kind"] == "ingest":
            msg = pipeline.ingest(job, report)
        elif job["kind"] == "report":
            msg = muscle_report.run(job["record_id"], report)
        else:
            pipeline.process(job["record_id"], report)
            msg = "Processed"
        db.ex("UPDATE job SET status='done', progress=1, message=%s, finished_at=now() WHERE id=%s", (msg, jid))
        print(f"[{jid}] done: {msg}", flush=True)
    except Exception as e:
        traceback.print_exc()
        if job["record_id"]:
            db.ex("UPDATE record SET status='failed' WHERE id=%s AND status='processing'", (job["record_id"],))
        db.ex("UPDATE job SET status='failed', error=%s, finished_at=now() WHERE id=%s", (str(e)[:2000], jid))


def update_tables():
    """Apply setup/schema.sql (safe to repeat), so tables added by a newer version exist."""
    from pathlib import Path
    import psycopg
    import config
    try:
        sql = (Path(__file__).resolve().parent / "setup" / "schema.sql").read_text(encoding="utf-8")
        with psycopg.connect(config.PG_DSN, autocommit=True) as c:
            c.execute(sql)
    except Exception as e:
        print("Could not update the tables (run: python setup\\init_db.py):", str(e).strip().splitlines()[0], flush=True)


def main():
    update_tables()
    threading.Thread(target=beat, daemon=True).start()
    # jobs left 'running' by a worker that was stopped: put them back
    for j in db.q("SELECT id FROM job WHERE status='running'"):
        db.ex("UPDATE job SET status='queued' WHERE id=%s", (j["id"],))
        jobs.r().lpush(jobs.QUEUE, j["id"])
    # jobs queued in PostgreSQL but missing from Redis (Redis was restarted)
    queued = set(jobs.r().lrange(jobs.QUEUE, 0, -1))
    for j in db.q("SELECT id FROM job WHERE status='queued' ORDER BY created_at"):
        if j["id"] not in queued:
            jobs.r().lpush(jobs.QUEUE, j["id"])
    print("Worker ready. Waiting for jobs (Ctrl+C to stop).", flush=True)
    while True:
        try:
            item = jobs.r().brpop(jobs.QUEUE, timeout=5)
        except redis.RedisError as e:
            print("Redis not reachable, retrying:", e, flush=True)
            time.sleep(3)
            continue
        if item:
            run(item[1])


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
