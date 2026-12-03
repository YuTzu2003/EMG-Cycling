"""登入／登出路由。

沒有自助註冊：帳號由管理頁面或 `python manage.py create-user` 建立。
"""
from __future__ import annotations

from urllib.parse import urlparse
import psycopg

from flask import Blueprint, abort, flash, jsonify, redirect, render_template, request, session, url_for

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


@auth_bp.get("/account")
@auth.login_required
def account():
    user = auth.get_account(auth.current_user()["user_id"])
    if not user:
        auth.logout_user()
        return redirect(url_for("auth.login"))
    return render_template("account.html", account=user, issued_key=None)


@auth_bp.post("/account/password")
@auth.login_required
def account_password():
    user = auth.current_user()
    new_password = request.form.get("new_password", "")
    if new_password != request.form.get("confirm_password", ""):
        flash("兩次輸入的新密碼不一致。", "danger")
    else:
        try:
            if auth.change_own_password(user["user_id"], request.form.get("current_password", ""), new_password):
                auth.audit("password_changed", target=user["username"])
                flash("密碼已更新。", "success")
            else:
                flash("目前密碼不正確。", "danger")
        except ValueError as exc:
            flash(str(exc), "danger")
    return redirect(url_for("auth.account"))


@auth_bp.post("/account/token")
@auth.login_required
def account_token():
    account = auth.get_account(auth.current_user()["user_id"])
    if not account:
        abort(404)
    try:
        token = auth.create_token(account["username"])
    except ValueError as exc:
        flash(str(exc), "danger")
        return redirect(url_for("auth.account"))
    auth.audit("token_rotated", target=account["username"])
    account = auth.get_account(auth.current_user()["user_id"])
    response = render_template("account.html", account=account, issued_key=token)
    return response, 200, {"Cache-Control": "no-store"}


@auth_bp.post("/account/token/copy")
@auth.login_required
def account_token_copy():
    try:
        token = auth.get_own_token(auth.current_user()["user_id"])
    except (ValueError, psycopg.Error):
        return jsonify({"error": "無法解密金鑰，請確認伺服器加密設定。"}), 503, {"Cache-Control": "no-store"}
    if not token:
        return jsonify({"error": "此金鑰無法還原，請重發金鑰。"}), 404, {"Cache-Control": "no-store"}
    auth.audit("token_copied", target=auth.current_user()["username"])
    return jsonify({"token": token}), 200, {"Cache-Control": "no-store"}


@auth_bp.get("/admin/users")
@auth.admin_required
def users():
    issued = session.pop("issued_token", None)
    return render_template("users.html", users=auth.list_users(), issued_token=issued,
                           selected_username=request.args.get("selected", ""))


@auth_bp.get("/admin/users/<username>/api-activity")
@auth.admin_required
def user_api_activity(username: str):
    if not any(item["username"] == username for item in auth.list_users()):
        abort(404)
    return jsonify({"events": auth.list_api_activity(username, request.args.get("q", ""))})


@auth_bp.post("/admin/users")
@auth.admin_required
def create_user():
    try:
        auth.create_user(
            request.form.get("username", ""), request.form.get("password", ""),
            request.form.get("display_name", ""), request.form.get("role", "user"),
        )
        auth.audit("user_created", target=request.form.get("username", "")[:64])
        flash("已建立使用者。", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users", selected=request.form.get("username", "").strip()))


@auth_bp.post("/admin/users/<username>")
@auth.admin_required
def update_user(username: str):
    role = request.form.get("role", "user")
    actor = auth.current_user() or {}
    if username == actor.get("username") and role != "admin":
        flash("不可降級目前登入的管理員。", "danger")
        return redirect(url_for("auth.users", selected=username))
    try:
        if not auth.update_user(username, role=role):
            abort(404)
        auth.audit("user_updated", target=username, detail=f"role={role}")
        flash("使用者設定已更新。", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users", selected=username))


@auth_bp.post("/admin/users/<username>/profile")
@auth.admin_required
def update_user_profile(username: str):
    role = request.form.get("role", "")
    if username == (auth.current_user() or {}).get("username") and role != "admin":
        flash("不可降級目前登入的管理員。", "danger")
        return redirect(url_for("auth.users", selected=username))
    try:
        if not auth.update_user_profile(
            username, display_name=request.form.get("display_name", ""),
            role=role, password=request.form.get("password", ""),
        ):
            abort(404)
        auth.audit("user_profile_updated", target=username)
        flash("使用者資料已更新。", "success")
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users", selected=username))


@auth_bp.post("/admin/users/<username>/delete")
@auth.admin_required
def delete_user(username: str):
    actor = auth.current_user() or {}
    if username == actor.get("username"):
        flash("不可刪除目前登入的管理員帳號。", "danger")
        return redirect(url_for("auth.users", selected=username))
    if auth.delete_user(username):
        auth.audit("user_deleted", target=username)
        flash(f"已刪除使用者 {username}。", "success")
    else:
        abort(404)
    return redirect(url_for("auth.users"))


@auth_bp.post("/admin/users/<username>/token")
@auth.admin_required
def reset_token(username: str):
    try:
        token = auth.create_token(username)
        auth.audit("token_rotated", target=username)
        session["issued_token"] = {"username": username, "token": token}
    except ValueError as exc:
        flash(str(exc), "danger")
    return redirect(url_for("auth.users", selected=username))


@auth_bp.post("/admin/users/<username>/token/revoke")
@auth.admin_required
def revoke_token(username: str):
    if auth.revoke_token(username):
        auth.audit("token_revoked", target=username)
        flash(f"已撤銷 {username} 的 API 金鑰。", "success")
    else:
        flash("找不到該帳號或尚無金鑰。", "danger")
    return redirect(url_for("auth.users", selected=username))
