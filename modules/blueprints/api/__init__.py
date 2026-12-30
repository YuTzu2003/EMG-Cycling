from __future__ import annotations

from .endpoints import api_bp
from . import mobile  # noqa: F401  註冊手機 App 用的 /api/v1/sessions 等端點

__all__ = ["api_bp"]
