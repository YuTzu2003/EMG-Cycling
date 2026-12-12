from flask import Blueprint

analysis_bp = Blueprint("analysis", __name__, template_folder="templates")

# 藍圖建立後才載入路由，views 與 video.routes 因此不必互相匯入。
from modules.blueprints.analysis import views  # noqa: E402,F401

__all__ = ["analysis_bp"]
