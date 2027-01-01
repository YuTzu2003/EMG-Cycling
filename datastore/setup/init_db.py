"""Create or update the tables.  Usage:  python setup/init_db.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import psycopg
import config

sql = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
with psycopg.connect(config.PG_DSN, autocommit=True) as conn:
    conn.execute(sql)
    v = conn.execute("SELECT extversion FROM pg_extension WHERE extname='timescaledb'").fetchone()
    print("Schema ready. TimescaleDB", v[0] if v else "NOT INSTALLED")
for d in ("uploads", "records", "tmp"):
    (config.STORAGE_DIR / d).mkdir(parents=True, exist_ok=True)
print("Storage folder:", config.STORAGE_DIR)
