"""Read-only web/system smoke test against the database named by PG_NAME.

Run against a restored migration test database, never the production database:
    $env:PG_NAME='emg_migration_test2'
    .venv/Scripts/python.exe scripts/system_smoke.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.blueprints import create_app
from modules.services import pg


def main() -> None:
    database = os.environ.get("PG_NAME")
    if not database or database == "emg":
        raise SystemExit("Set PG_NAME to an isolated test database.")
    with pg.connect() as conn, conn.cursor() as cur:
        counts = {}
        for table in ("patient", "session", "session_channel", "session_baseline",
                      "emg_sample", "emg_feature", "source_file", "app_user"):
            cur.execute(f"SELECT count(*) FROM {table}")
            counts[table] = cur.fetchone()[0]
        cur.execute("SELECT capture_id FROM session ORDER BY session_id LIMIT 1")
        capture_id = cur.fetchone()[0]
        cur.execute("SELECT user_id, username FROM app_user WHERE is_active ORDER BY user_id LIMIT 1")
        user_id, username = cur.fetchone()
    app = create_app()
    app.testing = True
    client = app.test_client()
    with client.session_transaction() as session:
        session["auth_user"] = {"user_id": user_id, "username": username,
                                "display_name": username}
    paths = ("/", "/patients", "/sessions", "/upload", "/compare", "/raw/",
             f"/sessions/{capture_id}")
    for path in paths:
        response = client.get(path)
        if response.status_code != 200:
            raise AssertionError(f"{path}: HTTP {response.status_code}: {response.get_data(as_text=True)[:200]}")
    print(f"PASS: {len(paths)} web routes; counts={counts}")


if __name__ == "__main__":
    main()
