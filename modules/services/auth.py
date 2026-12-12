"""帳號、登入狀態、API 金鑰與操作紀錄。"""
from __future__ import annotations
import hashlib
import os
import secrets
from functools import wraps
from flask import abort, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from modules.common import format_local_time, rows_as_dicts
from modules.services import pg

SESSION_KEY = "auth_user"
ROLES = {"admin", "user"}


def create_user(username: str, password: str, display_name: str | None = None,
                role: str = "user") -> int:
    username = (username or "").strip()
    if not username or not password:
        raise ValueError("帳號與密碼不可空白。")
    if len(password) < 8:
        raise ValueError("密碼至少 8 個字元。")
    if role not in ROLES:
        raise ValueError("角色必須是 admin 或 user。")
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO app_user (username, password_hash, display_name, role)
               VALUES (%s,%s,%s,%s) ON CONFLICT (username) DO NOTHING RETURNING user_id""",
            (username, generate_password_hash(password), display_name or username, role),
        )
        row = cur.fetchone()
        if row is None:
            raise ValueError("這個帳號已經存在。")
        return row[0]


def bootstrap_admin(username: str, password: str, display_name: str | None = None) -> bool:
    username = (username or "").strip()
    if not username or not password:
        return False
    if len(password) < 8:
        raise ValueError("BOOTSTRAP_ADMIN_PASSWORD 至少需要 8 個字元。")
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM app_user LIMIT 1")
        if cur.fetchone():
            return False
        cur.execute(
            """INSERT INTO app_user (username, password_hash, display_name, role)
               VALUES (%s,%s,%s,'admin')""",
            (username, generate_password_hash(password), display_name or username),
        )
    return True


def set_password(username: str, password: str) -> bool:
    if len(password or "") < 8:
        raise ValueError("密碼至少 8 個字元。")
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE app_user SET password_hash=%s WHERE username=%s",
                    (generate_password_hash(password), (username or "").strip()))
        return cur.rowcount > 0


def change_own_password(user_id: int, current_password: str, new_password: str) -> bool:
    if len(new_password or "") < 8:
        raise ValueError("新密碼至少 8 個字元。")
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT password_hash FROM app_user WHERE user_id=%s FOR UPDATE", (user_id,))
        row = cur.fetchone()
        if not row or not check_password_hash(row[0], current_password or ""):
            return False
        cur.execute("UPDATE app_user SET password_hash=%s WHERE user_id=%s",
                    (generate_password_hash(new_password), user_id))
        return True


def get_account(user_id: int) -> dict | None:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT username, display_name, role, api_token IS NOT NULL AS token_active,
                              api_token_suffix AS token_suffix, api_token_encrypted IS NOT NULL AS token_recoverable
                       FROM app_user WHERE user_id=%s""", (user_id,))
        return next(iter(rows_as_dicts(cur)), None)


def update_user_profile(username: str, *, display_name: str, role: str, password: str = "") -> bool:
    display_name = (display_name or "").strip()
    if not display_name:
        raise ValueError("顯示名稱不可空白。")
    if role not in ROLES:
        raise ValueError("角色必須是 admin 或 user。")
    password = password or ""
    if password and len(password) < 8:
        raise ValueError("新密碼至少 8 個字元。")
    with pg.connect() as conn, conn.cursor() as cur:
        if password:
            cur.execute("UPDATE app_user SET display_name=%s, role=%s, password_hash=%s WHERE username=%s",
                        (display_name, role, generate_password_hash(password), username.strip()))
        else:
            cur.execute("UPDATE app_user SET display_name=%s, role=%s WHERE username=%s",
                        (display_name, role, username.strip()))
        return cur.rowcount > 0


def delete_user(username: str) -> bool:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("DELETE FROM app_user WHERE username=%s", (username.strip(),))
        return cur.rowcount > 0


def list_users() -> list[dict]:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT username, display_name, role, created_at,
                              last_login_at, token_created_at, token_last_used_at,
                              api_token IS NOT NULL AS token_active, api_token_suffix AS token_suffix
                       FROM app_user ORDER BY role DESC, username""")
        return rows_as_dicts(cur)


API_ACTIVITY = {"api_access": "API 讀取", "upload": "API 上傳", "upload_failed": "上傳失敗",
                "token_rotated": "建立／重發金鑰", "token_revoked": "撤銷金鑰"}


def list_api_activity(username: str, query: str = "", limit: int = 100) -> list[dict]:
    """帳號自己的 API 呼叫，以及管理員對其金鑰的操作；可用操作名稱、對象或說明搜尋。"""
    needle = query.strip()[:100]
    search = f"%{needle}%"
    matching = [action for action, label in API_ACTIVITY.items() if needle.casefold() in label.casefold()]
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT at, action, target, detail
               FROM audit_log
               WHERE ((actor = %s AND action IN ('api_access', 'upload', 'upload_failed'))
                   OR (target = %s AND action IN ('token_rotated', 'token_revoked')))
                 AND (action = ANY(%s) OR action ILIKE %s OR target ILIKE %s OR detail ILIKE %s)
               ORDER BY at DESC, audit_id DESC LIMIT %s""",
            (f"token:{username}", username, matching, search, search, search, min(max(limit, 1), 200)),
        )
        return [{"at": format_local_time(at, pattern="%Y/%m/%d %H:%M:%S"), "label": API_ACTIVITY[action],
                 "detail": " · ".join(filter(None, (target, detail))) or "—"}
                for at, action, target, detail in cur.fetchall()]


def authenticate(username: str, password: str) -> dict | None:
    """驗證帳號密碼，成功時更新最後登入時間。"""
    username = (username or "").strip()
    if not username or not password:
        return None
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT user_id, username, password_hash, display_name, role "
            "FROM app_user WHERE username = %s",
            (username,),
        )
        row = cur.fetchone()
        if not row or not check_password_hash(row[2], password):
            return None
        cur.execute("UPDATE app_user SET last_login_at = now() WHERE user_id = %s", (row[0],))
        return {"user_id": row[0], "username": row[1], "display_name": row[3], "role": row[4]}


def _token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def _token_encryption_key() -> str:
    """API 金鑰只存雜湊；另以此鑰匙加密一份，供使用者日後複製。"""
    key = os.environ.get("API_TOKEN_ENCRYPTION_KEY") or os.environ.get("WEB_SECRET_KEY")
    if not key:
        raise ValueError("伺服器尚未設定金鑰加密密碼，請聯絡管理員。")
    return key


def get_own_token(user_id: int) -> str | None:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT pgp_sym_decrypt(api_token_encrypted, %s) FROM app_user WHERE user_id=%s AND api_token IS NOT NULL AND api_token_encrypted IS NOT NULL", (_token_encryption_key(), user_id))
        row = cur.fetchone()
        return row[0] if row else None


def create_token(username: str) -> str:
    if not (username or "").strip():
        raise ValueError("請指定 token 所屬帳號。")
    token = secrets.token_urlsafe(32) + secrets.token_hex(3)[-5:]
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE app_user SET api_token=%s, api_token_suffix=%s, api_token_encrypted=pgp_sym_encrypt(%s, %s),
                      token_created_at=now(), token_last_used_at=NULL WHERE username=%s""",
            (_token_hash(token), token[-5:], token, _token_encryption_key(), username.strip()),
        )
        if not cur.rowcount:
            raise ValueError("找不到該帳號。")
    return token


def revoke_token(username: str) -> bool:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("UPDATE app_user SET api_token = NULL, api_token_suffix = NULL, api_token_encrypted = NULL WHERE username = %s", ((username or "").strip(),))
        return cur.rowcount > 0


def verify_token(token: str) -> dict | None:
    if not token:
        return None
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT user_id, username FROM app_user
               WHERE api_token = %s""",
            (_token_hash(token),),
        )
        row = cur.fetchone()
        if not row:
            return None
        cur.execute("UPDATE app_user SET token_last_used_at = now() WHERE user_id = %s", (row[0],))
        return {"label": row[1], "username": row[1]}


def list_tokens() -> list[dict]:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT username, token_created_at AS created_at, token_last_used_at AS last_used_at
               FROM app_user WHERE api_token IS NOT NULL ORDER BY token_created_at DESC"""
        )
        return rows_as_dicts(cur)


def audit(action: str, target: str | None = None, detail: str | None = None,
          actor: str | None = None) -> None:
    try:
        who = actor or current_actor()
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "") if request else None
        with pg.connect() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO audit_log (actor, action, target, detail, ip) VALUES (%s,%s,%s,%s,%s)",
                (who, action, target, detail, (ip or "").split(",")[0].strip() or None),
            )
    except Exception:
        pass


def current_user() -> dict | None:
    return session.get(SESSION_KEY)


def current_actor() -> str | None:
    token_actor = getattr(g, "api_actor", None)
    if token_actor:
        return f"token:{token_actor.get('label')}"
    user = current_user()
    return user.get("username") if user else None


def login_user(user: dict) -> None:
    session[SESSION_KEY] = {"user_id": user["user_id"], "username": user["username"],
                            "display_name": user.get("display_name"), "role": user.get("role", "user")}
    session.permanent = False


def logout_user() -> None:
    session.pop(SESSION_KEY, None)


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not current_user():
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        user = current_user()
        if not user:
            return redirect(url_for("auth.login", next=request.full_path))
        if user.get("role") != "admin":
            abort(403, "需要管理員權限。")
        return view(*args, **kwargs)
    return wrapped


def token_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        actor = verify_token(token)
        if not actor:
            audit("api_auth_failed", detail="invalid or missing bearer token", actor="unknown")
            abort(401, "需要有效的裝置 token。")
        g.api_actor = actor
        if request.endpoint not in {"api.ping", "api.upload"}:
            audit("api_access", target=request.path, detail=f"method={request.method}")
        return view(*args, **kwargs)
    return wrapped
