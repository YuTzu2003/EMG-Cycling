"""把一份原始 EMG CSV 入庫到 PostgreSQL + TimescaleDB。

用法：
    python scripts/pg_ingest_cli.py --csv sample_emg.csv --patient P-001 --name 測試病人
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

# 讓腳本能 import 專案模組
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.services.pg_ingest import ingest_emg_csv  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv", required=True)
    ap.add_argument("--patient", required=True, help="病人代碼 patient_code")
    ap.add_argument("--name", default=None, help="病人姓名")
    ap.add_argument("--action", default="ride", help="動作類型 action_type")
    ap.add_argument("--capture-id", default=None)
    args = ap.parse_args()

    summary = ingest_emg_csv(
        args.csv,
        patient_code=args.patient,
        patient_name=args.name,
        action_type=args.action,
        capture_id=args.capture_id,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
