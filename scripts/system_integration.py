"""Exercise Qt-style upload on an isolated database (never the production emg DB)."""
from __future__ import annotations

import csv
import io
import math
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.blueprints import create_app
from modules.blueprints.analysis.emg.sensor_mapping import csvColumnNames, loadMappings
from modules.services import auth, pg


def main() -> None:
    if not os.getenv("PG_NAME") or os.getenv("PG_NAME") == "emg":
        raise SystemExit("Set PG_NAME to an isolated test database.")
    root = Path(__file__).resolve().parents[1]
    out = io.StringIO(newline="")
    writer = csv.writer(out)
    writer.writerow(["time_seconds", *csvColumnNames(loadMappings(root / "sensor_mapping.json"))[:8]])
    for n in range(2000):
        t = n / 1000
        writer.writerow([f"{t:.3f}", *[f"{0.0001 * math.sin(2 * math.pi * 80 * t + ch):.8f}"
                                          for ch in range(8)]])
    payload = out.getvalue().encode("utf-8")
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT patient_id FROM patient ORDER BY id LIMIT 1")
        patient = cur.fetchone()[0]
        cur.execute("SELECT username FROM app_user WHERE is_active ORDER BY user_id LIMIT 1")
        username = cur.fetchone()[0]
    token = auth.create_token(username)
    try:
        client = create_app().test_client()
        headers = {"Authorization": f"Bearer {token}"}
        data = {"patient_code": patient, "capture_id": "SYSTEM-INTEGRATION-20261202",
                "emg": (io.BytesIO(payload), "system-emg.csv")}
        response = client.post("/api/v1/uploads", data=data, headers=headers,
                               content_type="multipart/form-data")
        if response.status_code not in (200, 201):
            raise AssertionError(f"upload HTTP {response.status_code}: {response.json}")
        with pg.connect() as conn, conn.cursor() as cur:
            cur.execute("SELECT session_id FROM session WHERE capture_id=%s", (data["capture_id"],))
            session_id = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM emg_feature WHERE session_id=%s", (session_id,))
            features = cur.fetchone()[0]
        if features == 0:
            raise AssertionError("Qt-style upload produced no RMS features")
        print(f"PASS: Qt-style upload HTTP {response.status_code}, {features} RMS features")
    finally:
        auth.revoke_token(username)


if __name__ == "__main__":
    main()
