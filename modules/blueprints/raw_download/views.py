"""網站「原始資料下載」功能。

- GET /raw/                         列出已入庫（ready）的測試
- GET /raw/<session_id>/emg.csv     串流該測試的原始 EMG 波形（寬表：time_seconds + 各通道，mV）

資料來源為 PostgreSQL + TimescaleDB 的 ``emg_sample``（原始 1000Hz 波形）。
以 server-side cursor 串流，不把整段載入記憶體。

⚠️ 安全前置（對應方案階段1）：此 Blueprint 尚未接登入／病人授權。正式對外（跨電腦）
開放前，必須加上登入與授權檢查，否則任何人都能下載臨床原始資料。
"""
from __future__ import annotations

import csv
import io
import re

from flask import Blueprint, Response, abort, render_template_string

from modules.services import auth, pg
from modules.services.normalized_sessions import format_local_datetime_seconds

raw_download_bp = Blueprint("raw_download", __name__, url_prefix="/raw")


@raw_download_bp.before_request
def _require_authorization():
    """原始臨床資料：一律需要登入（app 層也已全站要求登入，這裡再防一道）。"""
    if not auth.current_user():
        abort(403, "原始資料下載需要登入。")


def _safe_filename(value: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("._") or "session"
    return cleaned[:120]

_LIST_HTML = """
<!doctype html><html lang="zh-Hant"><head><meta charset="utf-8">
<title>原始資料下載</title>
<style>
 body{font-family:"Microsoft JhengHei",sans-serif;margin:2rem;color:#1f2a44}
 h1{color:#1f4e79} table{border-collapse:collapse;width:100%;max-width:960px}
 th,td{border:1px solid #c9d6e5;padding:.5rem .7rem;text-align:left}
 th{background:#1f4e79;color:#fff} tr:nth-child(even){background:#edf2f9}
 a.btn{background:#2e74b5;color:#fff;padding:.3rem .7rem;border-radius:4px;text-decoration:none}
 .muted{color:#888}
</style></head><body>
<h1>原始資料下載</h1>
<p class="muted">共 {{ rows|length }} 筆已入庫（ready）測試。資料來源：PostgreSQL + TimescaleDB。</p>
<table><tr><th>#</th><th>病人</th><th>capture_id</th><th>開始時間</th><th>長度(秒)</th><th>通道</th><th>下載</th></tr>
{% for r in rows %}
<tr><td>{{ r.session_id }}</td><td>{{ r.patient }}</td><td>{{ r.capture_id }}</td>
<td>{{ r.started_at }}</td><td>{{ r.test_time_sec }}</td><td>{{ r.channels }}</td>
<td><a class="btn" href="{{ url_for('raw_download.download_emg', session_id=r.session_id) }}">EMG CSV</a></td></tr>
{% else %}
<tr><td colspan="7" class="muted">目前沒有已入庫的測試。</td></tr>
{% endfor %}
</table></body></html>
"""


@raw_download_bp.get("/")
def index() -> str:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT s.session_id, p.patient_id, s.capture_id, s.started_at, s.test_time_sec,
                      (SELECT count(*) FROM session_channel sc WHERE sc.session_id = s.session_id)
               FROM session s JOIN patient p ON p.patient_id = s.patient_id
               WHERE s.state = 'ready'
                 AND EXISTS (SELECT 1 FROM emg_sample e WHERE e.session_id = s.session_id)
               ORDER BY s.created_at DESC"""
        )
        rows = [
            {"session_id": r[0], "patient": r[1], "capture_id": r[2],
             "started_at": format_local_datetime_seconds(r[3]),
             "test_time_sec": r[4], "channels": r[5]}
            for r in cur.fetchall()
        ]
    return render_template_string(_LIST_HTML, rows=rows)


def _channels(cur, session_id: int) -> list[tuple[int, str]]:
    """回傳 [(channel_no, 欄位標題)]，依 channel_no 排序（可能有缺口）。"""
    cur.execute(
        """SELECT sc.channel_no, COALESCE(sc.muscle_label, 'ch'||sc.channel_no)
           FROM session_channel sc
           WHERE sc.session_id = %s ORDER BY sc.channel_no""",
        (session_id,),
    )
    return [(int(no), f"{name} (mV)") for no, name in cur.fetchall()]


@raw_download_bp.get("/<int:session_id>/emg.csv")
def download_emg(session_id: int) -> Response:
    # 先確認 session 存在且 ready，取得 started_at 與通道標籤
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
    labels = [label for _no, label in channels]
    # channel_no → 輸出欄位位置（處理通道編號有缺口的情況，Codex 審查）
    position = {no: index for index, (no, _label) in enumerate(channels)}
    n = len(channels)

    def row_csv(elapsed: float, buffer: list[str]) -> str:
        line = io.StringIO()
        csv.writer(line).writerow([f"{elapsed:.4f}", *buffer])
        return line.getvalue()

    def generate():
        header = io.StringIO()
        csv.writer(header).writerow(["time_seconds", *labels])
        yield header.getvalue()
        with pg.connect() as conn, conn.cursor(name=f"raw_{session_id}") as cur:
            cur.itersize = 20000
            cur.execute(
                "SELECT ts, channel_no, emg_value_mv FROM emg_sample "
                "WHERE session_id = %s ORDER BY ts, channel_no",
                (session_id,),
            )
            current_ts = None
            buffer = [""] * n
            for ts, channel_no, value_mv in cur:
                if current_ts is None:
                    current_ts = ts
                if ts != current_ts:
                    yield row_csv((current_ts - started_at).total_seconds(), buffer)
                    buffer = [""] * n
                    current_ts = ts
                index = position.get(channel_no)
                if index is not None:
                    buffer[index] = f"{value_mv:.6f}"
            if current_ts is not None:
                yield row_csv((current_ts - started_at).total_seconds(), buffer)

    auth.audit("download_raw", target=capture_id, detail=f"session_id={session_id} channels={n}")
    filename = f"emg_raw_{_safe_filename(capture_id)}.csv"
    return Response(
        generate(),
        mimetype="text/csv",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
