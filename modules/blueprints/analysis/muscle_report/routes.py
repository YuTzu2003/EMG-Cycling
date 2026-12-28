"""肌群報告的路由：重新計算與下載 PDF。"""
from __future__ import annotations

from flask import abort, send_file
from werkzeug.utils import secure_filename

from modules.blueprints.analysis import analysis_bp
from modules.blueprints.analysis.video.routes import enqueue_job
from modules.services import normalized_sessions, video_jobs

from . import engine

JOB_KIND = "report"
VIEWS = {"scores": "整體分數", "normal": "與正常值比較", "quality": "訊號品質與對時"}


@video_jobs.handler("muscle-report")
def _build_report(session_id, _kind, stage):
    engine.build(session_id, stage)


@analysis_bp.post("/sessions/<session_id>/muscle-report")
def create_muscle_report(session_id: str):
    """影片分析會一併更新報告；只有來源 CSV 更換後才需要單獨重新計算。"""
    if not normalized_sessions.exists(session_id):
        abort(404)
    return enqueue_job(session_id, JOB_KIND, ("muscle-report",))


@analysis_bp.get("/sessions/<session_id>/muscle-report.pdf")
def download_muscle_report(session_id: str):
    if not normalized_sessions.exists(session_id):
        abort(404)
    saved = engine.load(session_id)
    path = engine.pdf_path(session_id, saved["pdf"]) if saved and saved["pdf"] else None
    if path is None or not path.is_file():
        abort(404)
    response = send_file(path, mimetype="application/pdf", as_attachment=True,
                         download_name=secure_filename(f"muscle-report-{session_id}.pdf"))
    response.headers["Cache-Control"] = "no-store"
    return response
