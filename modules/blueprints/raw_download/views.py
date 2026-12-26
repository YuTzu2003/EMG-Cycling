"""原始資料下載：列出測試並串流輸出 EMG CSV。"""
from __future__ import annotations

import csv
import io
import re
from itertools import groupby

from flask import Blueprint, Response, abort, render_template

from modules.common import format_local_time
from modules.services import auth, pg
from modules.services.normalized_sessions import DURATION_SQL

raw_download_bp = Blueprint("raw_download", __name__, url_prefix="/raw", template_folder="templates")


@raw_download_bp.before_request
def _require_authorization():
    if not auth.current_user():
        abort(403, "原始資料下載需要登入。")


def _safe_filename(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._") or "session"
    return cleaned[:120]


@raw_download_bp.get("/")
def index() -> str:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            f"""SELECT s.session_id, p.patient_id, s.capture_id, s.started_at, {DURATION_SQL},
                      (SELECT count(*) FROM session_channel sc WHERE sc.session_id = s.session_id)
               FROM session s JOIN patient p ON p.patient_id = s.patient_id
               WHERE s.state = 'ready'
                 AND EXISTS (SELECT 1 FROM emg_sample e WHERE e.session_id = s.session_id)
               ORDER BY s.created_at DESC"""
        )
        rows = [
            {"session_id": r[0], "patient": r[1], "capture_id": r[2],
             "started_at": format_local_time(r[3]),
             "test_time_sec": r[4], "channels": r[5]}
            for r in cur.fetchall()
        ]
    return render_template("raw_downloads.html", rows=rows)


def _channels(cur, session_id: int) -> list[tuple[int, str]]:
    cur.execute(
        """SELECT sc.channel_no, COALESCE(sc.muscle_label, 'ch'||sc.channel_no)
           FROM session_channel sc
           WHERE sc.session_id = %s ORDER BY sc.channel_no""",
        (session_id,),
    )
    return [(int(no), f"{name} (mV)") for no, name in cur.fetchall()]


@raw_download_bp.get("/<int:session_id>/emg.csv")
def download_emg(session_id: int) -> Response:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT state, started_at, capture_id FROM session WHERE session_id = %s",
            (session_id,),
        )
        meta = cur.fetchone()
        if not meta:
            abort(404, "找不到該測試。")
        state, started_at, capture_id = meta
        if state != "ready":
            abort(409, f"測試尚未就緒（狀態 {state}）。")
        channels = _channels(cur, session_id)

    def csv_line(values: list[str]) -> str:
        line = io.StringIO()
        csv.writer(line).writerow(values)
        return line.getvalue()

    def generate():
        """伺服器端游標逐批讀取，把同一時間的各通道合併成一列，整段波形不會一次載入記憶體。"""
        yield csv_line(["time_seconds", *(label for _no, label in channels)])
        with pg.connect() as conn, conn.cursor(name=f"raw_{session_id}") as cur:
            cur.itersize = 20000
            cur.execute(
                "SELECT ts, channel_no, emg_value_mv FROM emg_sample "
                "WHERE session_id = %s ORDER BY ts, channel_no",
                (session_id,),
            )
            for ts, samples in groupby(cur, key=lambda row: row[0]):
                values = {channel_no: f"{value_mv:.6f}" for _ts, channel_no, value_mv in samples}
                yield csv_line([f"{(ts - started_at).total_seconds():.4f}",
                                *(values.get(no, "") for no, _label in channels)])

    auth.audit("download_raw", target=capture_id, detail=f"session_id={session_id} channels={len(channels)}")
    filename = f"emg_raw_{_safe_filename(capture_id)}.csv"
    return Response(
        generate(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
