"""Check that everything the platform needs is installed and reachable.
Usage:  python setup/check_install.py"""
import importlib
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
ok = True


def line(good, name, detail="", required=True):
    global ok
    mark = "OK  " if good else ("FAIL" if required else "--  ")
    if not good and required:
        ok = False
    print(f"[{mark}] {name:22s} {detail}")


line(sys.version_info >= (3, 10), "Python", sys.version.split()[0] + ("" if sys.version_info >= (3, 10) else "  (3.10 or newer needed)"))
for mod in ("flask", "waitress", "psycopg", "psycopg_pool", "redis", "numpy", "scipy", "pandas", "cv2"):
    try:
        importlib.import_module(mod)
        from importlib.metadata import version
        line(True, "package " + mod, importlib.import_module(mod).__version__ if mod == "cv2" else version(mod.replace("_", "-")))
    except ImportError:
        line(False, "package " + mod, "missing: pip install -r requirements.txt")

models = Path(__file__).resolve().parent.parent / "models"
have = all((models / f).exists() for f in ("person_detection_mediapipe_2023mar.onnx", "pose_estimation_mediapipe_2023mar.onnx"))
line(have, "pose models", "present" if have else "missing from the models folder: no crank angle from video", required=False)

try:
    import config
    import psycopg
    with psycopg.connect(config.PG_DSN, connect_timeout=5) as c:
        line(True, "PostgreSQL", c.execute("SHOW server_version").fetchone()[0])
        v = c.execute("SELECT extversion FROM pg_extension WHERE extname='timescaledb'").fetchone()
        line(bool(v), "TimescaleDB", v[0] if v else "extension missing: run setup\\create_database.sql as postgres")
        t = c.execute("SELECT to_regclass('public.emg_sample')").fetchone()[0]
        line(bool(t), "tables", "present" if t else "missing: python setup/init_db.py")
        t2 = c.execute("SELECT to_regclass('public.crank_sample')").fetchone()[0] and c.execute("SELECT to_regclass('public.body_sample')").fetchone()[0]
        line(bool(t2), "tables for video results", "present" if t2 else "missing: run  python setup/init_db.py  once more")
        if t:
            try:
                lic = c.execute("SHOW timescaledb.license").fetchone()[0]
                line(lic == "timescale", "compression", "available" if lic == "timescale"
                     else "Apache edition: raw EMG will be stored uncompressed", required=False)
            except Exception:
                pass
    with psycopg.connect(config.PG_RO_DSN, connect_timeout=5) as c:
        line(True, "read-only account", "emg_ro")
except Exception as e:
    line(False, "PostgreSQL", str(e).strip().splitlines()[0])

try:
    import redis
    r = redis.Redis.from_url(config.REDIS_URL, socket_connect_timeout=3)
    line(True, "Redis", r.info("server").get("redis_version", ""))
    line(r.get(config.REDIS_PREFIX + "worker:heartbeat") is not None, "worker", "running or not (start it: python worker.py)", required=False)
except Exception as e:
    line(False, "Redis", str(e).splitlines()[0] + "  (Windows: is the Memurai service running?)")

line(bool(shutil.which("ffmpeg") and shutil.which("ffprobe")), "ffmpeg / ffprobe",
     "found" if shutil.which("ffmpeg") else "not on PATH: videos are served as uploaded (optional)", required=False)
print("\nAll required parts are ready." if ok else "\nSomething required is missing: see FAIL above.")
sys.exit(0 if ok else 1)
