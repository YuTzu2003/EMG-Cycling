from __future__ import annotations
import hashlib
import os
import secrets
from functools import wraps
from flask import abort, g, request
from modules.services import auth, pg

def session_days() -> int:
    try:
        return max(1, int(os.getenv("MOBILE_SESSION_DAYS", "30")))
    except ValueError:
        return 30

def _hash(token: str) -> str:
    return hashlib.sha256(("mobile:" + (token or "")).encode("utf-8")).hexdigest()

MAX_DEVICES = 5   # 每個帳號最多同時登入的手機數；超過時登出最久沒用的那台
_LAST_ACTIVE = "COALESCE(last_used_at, created_at)"

def issue(user_id: int, device_name: str | None = None) -> str:
    """發一把新憑證；同帳號已登入滿 MAX_DEVICES 台時，踢掉最久沒用的。"""
    token = secrets.token_urlsafe(32)
    with pg.connect() as conn, conn.cursor() as cur:
        # 鎖住帳號列，避免同時登入時超過上限
        cur.execute("SELECT 1 FROM app_user WHERE user_id = %s FOR UPDATE", (user_id,))
        cur.execute("DELETE FROM mobile_session WHERE user_id = %s AND expires_at <= now()", (user_id,))
        cur.execute(
            """INSERT INTO mobile_session (user_id, token_hash, device_name, expires_at)
               VALUES (%s, %s, %s, now() + make_interval(days => %s))""",
            (user_id, _hash(token), (device_name or "").strip()[:80] or None, session_days()),
        )
        cur.execute(
            f"""DELETE FROM mobile_session WHERE mobile_session_id IN (
                    SELECT mobile_session_id FROM mobile_session WHERE user_id = %s
                    ORDER BY {_LAST_ACTIVE} DESC, mobile_session_id DESC OFFSET %s)""",
            (user_id, MAX_DEVICES),
        )
    return token


def list_devices() -> dict[str, list[dict]]:
    """各帳號目前登入中的手機，最近使用的在前。"""
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT u.username, m.mobile_session_id, m.device_name, m.created_at,
                      COALESCE(m.last_used_at, m.created_at) AS last_active
                  FROM mobile_session m JOIN app_user u ON u.user_id = m.user_id
                 WHERE m.expires_at > now()
                 ORDER BY last_active DESC"""
        )
        devices: dict[str, list[dict]] = {}
        for username, session_id, name, created_at, last_active in cur.fetchall():
            devices.setdefault(username, []).append({
                "id": session_id, "device_name": name or "未命名裝置",
                "created_at": created_at, "last_active_at": last_active})
        return devices


def revoke_device(username: str, session_id: int) -> bool:
    """管理員從網站登出某帳號的某台手機。"""
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """DELETE FROM mobile_session m USING app_user u
                WHERE m.mobile_session_id = %s AND u.user_id = m.user_id AND u.username = %s""",
            (session_id, username),
        )
        return cur.rowcount > 0


def verify(token: str) -> dict | None:
    if not token:
        return None
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE mobile_session m
                  SET last_used_at = now(), expires_at = now() + make_interval(days => %s)
                 FROM app_user u
                WHERE m.token_hash = %s AND m.expires_at > now() AND u.user_id = m.user_id
            RETURNING m.mobile_session_id, u.user_id, u.username, u.role, m.device_name""",
            (session_days(), _hash(token)),
        )
        row = cur.fetchone()
    if not row:
        return None
    return {"mobile_session_id": row[0], "user_id": row[1], "username": row[2], "role": row[3],
            "label": row[4] or "mobile"}


def revoke(token: str) -> bool:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM mobile_session WHERE token_hash = %s", (_hash(token),))
        removed = cur.rowcount > 0
        cur.execute("DELETE FROM mobile_session WHERE expires_at <= now()")  # 順手清掉過期的
        return removed


def bearer() -> str:
    header = request.headers.get("Authorization", "")
    return header[7:].strip() if header.lower().startswith("bearer ") else ""


def login_required(view):
    """手機端點用：只接受 App 登入取得的憑證，不接受收集端的裝置金鑰。"""
    @wraps(view)
    def wrapped(*args, **kwargs):
        actor = verify(bearer())
        if not actor:
            auth.audit("api_auth_failed", detail="invalid or expired mobile token", actor="unknown")
            abort(401, "請重新登入 App。")
        g.api_actor = actor
        auth.audit("api_access", target=request.path, detail=f"method={request.method}; mobile",
                   actor=actor["username"])
        return view(*args, **kwargs)
    return wrapped
