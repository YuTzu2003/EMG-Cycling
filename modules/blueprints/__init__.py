"""Flask 應用程式組裝：設定、登入與 CSRF 檢查、共用模板變數與各 Blueprint 註冊。"""
from __future__ import annotations
import logging
import os
import secrets
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv
from flask import Blueprint, Flask, abort, redirect, render_template, request, session, url_for
from werkzeug.exceptions import RequestEntityTooLarge
from werkzeug.middleware.proxy_fix import ProxyFix

from modules.common import LOCAL_TIMEZONE, ROOT, duration_label, format_local_time
from modules.services import auth as _auth
from modules.services.file_storage import cleanup_temporary_files
from modules.services.normalized_sessions import list_sessions
from modules.services.patients import list_patients

from .analysis import analysis_bp
from .analysis.video.routes import MAX_VIDEO_UPLOAD_BYTES, VIDEO_UPLOAD_ENDPOINT, SESSION_UPLOAD_ENDPOINT
from .api import api_bp
from .auth import auth_bp
from .patient import patient_bp
from .raw_download import raw_download_bp
from .system import system_bp

PUBLIC_ENDPOINTS = {"auth.login", "static"}
general_bp = Blueprint("general", __name__)


@general_bp.get("/")
def dashboard():
    sessions = list_sessions()
    for row in sessions[:5]:
        row["duration_label"] = duration_label(row.get("duration_seconds"))
        test_item = str(row.get("test_item") or "").strip()
        if not test_item or test_item.casefold() in {"csv import", "csv_import", "csv 匯入", "csv匯入"}:
            items = [label for key, label in (("emg_count", "肌電 RMS 測試"), ("pedal_count", "踏板測試"),
                                             ("trainer_count", "訓練器測試")) if row[key]]
            if not items and row["baseline_count"]:
                items = ["肌電基準測試"]
            row["test_item"] = "、".join(items) or "未記錄"
    return render_template(
        "dashboard.html",
        patients=list_patients(),
        sessions=sessions[:5],
        session_count=len(sessions),
    )


def _format_datetime(value, empty: str = "—") -> str:
    return format_local_time(value, empty, "%Y/%m/%d %H:%M")


def _configure_logging() -> None:
    level_name = os.environ.get("WEB_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(level=getattr(logging, level_name, logging.INFO), force=True,
                        format="%(asctime)s | %(levelname)s | %(message)s", datefmt="%Y-%m-%d %H:%M:%S")


def create_app(test_config: dict | None = None) -> Flask:
    """建立應用程式；預設管理員只在資料庫沒有帳號時建立。"""
    load_dotenv(ROOT / ".env", override=False)
    _configure_logging()
    _auth.bootstrap_admin(
        os.environ.get("BOOTSTRAP_ADMIN_USERNAME", "Admin"),
        os.environ.get("BOOTSTRAP_ADMIN_PASSWORD", "Admin123@@@"),
        os.environ.get("BOOTSTRAP_ADMIN_DISPLAY_NAME", "系統管理員"),
    )
    cleanup_temporary_files()
    app = Flask(
        __name__,
        template_folder=str(Path(__file__).resolve().parent / "templates"),
        static_folder=str(ROOT / "static"),
    )
    app.config.update(
        SECRET_KEY=os.environ.get("WEB_SECRET_KEY") or secrets.token_hex(32),
        MAX_CONTENT_LENGTH=256 * 1024 * 1024,
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        REQUIRE_HTTPS=os.environ.get("WEB_BEHIND_HTTPS_PROXY") == "1",
        TEMPLATES_AUTO_RELOAD=True,
    )
    if test_config:
        app.config.update(test_config)
    app.add_template_filter(_format_datetime, "datetime_tw")
    app.config["SESSION_COOKIE_SECURE"] = bool(app.config["REQUIRE_HTTPS"])
    if app.config["REQUIRE_HTTPS"]:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

    @app.context_processor
    def csrf_context():
        token = session.get("csrf_token")
        if not token:
            token = secrets.token_urlsafe(32)
            session["csrf_token"] = token
        return {"csrf_token": token}

    @app.context_processor
    def auth_context():
        return {"current_user": _auth.current_user(), "current_year": datetime.now(LOCAL_TIMEZONE).year}

    @app.before_request
    def protect_requests():
        """每個請求的共同檢查：HTTPS、CSRF、登入。/api/ 改由 API 金鑰驗證。"""
        if app.config["REQUIRE_HTTPS"] and not request.is_secure:
            abort(403, "HTTPS proxy is required for this site.")
        if request.path.startswith("/api/"):
            return None
        if request.endpoint in {VIDEO_UPLOAD_ENDPOINT, SESSION_UPLOAD_ENDPOINT}:
            request.max_content_length = MAX_VIDEO_UPLOAD_BYTES
        if request.method in {"POST", "PUT", "PATCH", "DELETE"}:
            expected = session.get("csrf_token", "")
            supplied = request.form.get("csrf", "")
            if not expected or not secrets.compare_digest(expected, supplied):
                abort(400, "Invalid CSRF token.")
        if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
            return None
        if not _auth.current_user():
            if request.method == "GET":
                return redirect(url_for("auth.login", next=request.full_path))
            abort(401, "請先登入。")

    @app.errorhandler(RequestEntityTooLarge)
    def too_large(_error):
        return render_template("error.html", message="上傳檔案不可超過 256 MB。"), 413

    for blueprint in (auth_bp, general_bp, patient_bp, analysis_bp, raw_download_bp, system_bp, api_bp):
        app.register_blueprint(blueprint)
    return app
