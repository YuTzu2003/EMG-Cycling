"""登入／登出路由。

沒有自助註冊：帳號請用 `python scripts/manage_auth.py create-user` 建立。
"""
from __future__ import annotations

from urllib.parse import urlparse

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for

from modules.services import auth

auth_bp = Blueprint("auth", __name__)


def _safe_next(target: str | None) -> str:
    """只允許站內相對路徑，避免 open redirect。"""
    if not target:
        return url_for("general.dashboard")
    parsed = urlparse(target)
    if parsed.scheme or parsed.netloc or not target.startswith("/"):
        return url_for("general.dashboard")
    return target


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    next_target = request.values.get("next", "")
    if auth.current_user():
        return redirect(_safe_next(next_target))
    if request.method == "POST":
        username = request.form.get("username", "")
        password = request.form.get("password", "")
        user = auth.authenticate(username, password)
        if user:
            auth.login_user(user)
            auth.audit("login", target=user["username"], actor=user["username"])
            return redirect(_safe_next(next_target))
        auth.audit("login_failed", target=(username or "").strip()[:64] or None, actor="unknown")
        flash("帳號或密碼不正確。", "danger")
    return render_template("login.html", next=next_target)


@auth_bp.post("/logout")
def logout():
    user = auth.current_user()
    if user:
        auth.audit("logout", target=user.get("username"), actor=user.get("username"))
    auth.logout_user()
    flash("已登出。", "success")
    return redirect(url_for("auth.login"))


@auth_bp.get("/admin/users")
@auth.admin_required
def users():
    return render_template("users.html", users=auth.list_users())


@auth_bp.post("/admin/users")
@auth.admin_required
def create_user():
    try:
        auth.create_user(
            request.form.get("username", ""), request.form.get("password", ""),
            request.form.get("display_name", ""), request.form.get("role", "user"),
            request.form.get("is_active") == "on",
        )
        auth.audit("user_created", target=request.form.get("username", "")[:64])
        flash("已建立使用者。", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users"))


@auth_bp.post("/admin/users/<username>")
@auth.admin_required
def update_user(username: str):
    actor = auth.current_user() or {}
    role = request.form.get("role", "user")
    active = request.form.get("is_active") == "on"
    if username == actor.get("username") and (role != "admin" or not active):
        flash("不可停用或降級目前登入的管理員。", "danger")
        return redirect(url_for("auth.users"))
    try:
        if not auth.update_user(username, role=role, active=active):
            abort(404)
        auth.audit("user_updated", target=username, detail=f"role={role}; active={active}")
        flash("使用者設定已更新。", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users"))


@auth_bp.post("/admin/users/<username>/token")
@auth.admin_required
def reset_token(username: str):
    try:
        token = auth.create_token(username)
        auth.audit("token_rotated", target=username)
        flash(f"新的裝置 token（請立即複製）：{token}", "warning")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users"))
