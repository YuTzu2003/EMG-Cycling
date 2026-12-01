"""登入授權與稽核（PostgreSQL）。

- 網站使用者：`app_user`，密碼以 werkzeug 雜湊儲存（不存明碼）。
- 裝置 token：`app_user.api_token_sha256`，每個帳號一組，可重發或撤銷。
- 稽核：`audit_log`，記錄誰在何時對哪筆資料做了什麼。

沒有自助註冊：帳號由 scripts/manage_auth.py 建立，啟用後才能登入或領取 token。
"""
from __future__ import annotations

import hashlib
import secrets
from functools import wraps

from flask import abort, g, redirect, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from modules.services import pg

SESSION_KEY = "auth_user"
ROLES = {"admin", "user"}


# --------------------------------------------------------------------------- #
# 使用者
# --------------------------------------------------------------------------- #
def create_user(username: str, password: str, display_name: str | None = None,
                role: str = "user", active: bool = False) -> int:
    username = (username or "").strip()
    if not username or not password:
        raise ValueError("帳號與密碼不可空白。")
    if len(password) < 8:
        raise ValueError("密碼至少 8 個字元。")
    if role not in ROLES:
        raise ValueError("角色必須是 admin 或 user。")
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO app_user (username, password_hash, display_name, role, is_active)
               VALUES (%s,%s,%s,%s,%s) RETURNING user_id""",
            (username, generate_password_hash(password), display_name or username, role, active),
        )
        return cur.fetchone()[0]


def bootstrap_admin(username: str, password: str, display_name: str | None = None) -> bool:
    """Create the deployment's first administrator when the user table is empty.

    Once any user exists, startup leaves all accounts unchanged.
    """
    username = (username or "").strip()
    if not username or not password:
        return False
    if len(password) < 8:
        raise ValueError("BOOTSTRAP_ADMIN_PASSWORD 至少需要 8 個字元。")
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM app_user LIMIT 1")
        if cur.fetchone():
            return False
        cur.execute(
            """INSERT INTO app_user (username, password_hash, display_name, role, is_active)
               VALUES (%s,%s,%s,'admin',TRUE)""",
            (username, generate_password_hash(password), display_name or username),
        )
    return True


def set_password(username: str, password: str) -> bool:
    if len(password or "") < 8:
        raise ValueError("密碼至少 8 個字元。")
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE app_user SET password_hash=%s WHERE username=%s",
                    (generate_password_hash(password), (username or "").strip()))
        return cur.rowcount > 0


def activate_user(username: str) -> bool:
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE app_user SET is_active = TRUE WHERE username = %s", ((username or "").strip(),))
        return cur.rowcount > 0


def update_user(username: str, *, role: str, active: bool) -> bool:
    if role not in ROLES:
        raise ValueError("角色必須是 admin 或 user。")
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE app_user SET role=%s, is_active=%s WHERE username=%s",
                    (role, active, (username or "").strip()))
        return cur.rowcount > 0


def list_users() -> list[dict]:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("""SELECT username, display_name, role, is_active, created_at,
                              last_login_at, token_created_at, token_last_used_at
                       FROM app_user ORDER BY role DESC, username""")
        columns = ("username", "display_name", "role", "active", "created_at",
                   "last_login_at", "token_created_at", "token_last_used_at")
        return [dict(zip(columns, row)) for row in cur.fetchall()]


def authenticate(username: str, password: str) -> dict | None:
    """驗證帳密；成功回傳使用者資料並更新 last_login_at。"""
    username = (username or "").strip()
    if not username or not password:
        return None
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute(
            "SELECT user_id, username, password_hash, display_name, role, is_active "
            "FROM app_user WHERE username = %s",
            (username,),
        )
        row = cur.fetchone()
        if not row or not row[5] or not check_password_hash(row[2], password):
            return None
        cur.execute("UPDATE app_user SET last_login_at = now() WHERE user_id = %s", (row[0],))
        return {"user_id": row[0], "username": row[1], "display_name": row[3], "role": row[4]}


def user_count() -> int:
    with pg.connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM app_user WHERE is_active")
        return cur.fetchone()[0]


# --------------------------------------------------------------------------- #
# 裝置 token
# --------------------------------------------------------------------------- #
def _token_hash(token: str) -> str:
    return hashlib.sha256((token or "").encode("utf-8")).hexdigest()


def create_token(username: str) -> str:
    """替指定帳號建立單一 token；舊 token 隨更新失效。"""
    if not (username or "").strip():
        raise ValueError("請指定 token 所屬帳號。")
    token = secrets.token_urlsafe(32)
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE app_user SET api_token_sha256=%s, token_created_at=now(),
                      token_last_used_at=NULL WHERE username=%s AND is_active""",
            (_token_hash(token), username.strip()),
        )
        if not cur.rowcount:
            raise ValueError("找不到已啟用的帳號。")
    return token


def revoke_token(username: str) -> bool:
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute("UPDATE app_user SET api_token_sha256 = NULL WHERE username = %s", ((username or "").strip(),))
        return cur.rowcount > 0


def verify_token(token: str) -> dict | None:
    """驗證裝置 token；成功回傳 {label, username} 並更新 last_used_at。"""
    if not token:
        return None
    with pg.transaction() as conn, conn.cursor() as cur:
        cur.execute(
            """SELECT user_id, username FROM app_user
               WHERE api_token_sha256 = %s AND is_active""",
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
            """SELECT username, username, is_active, token_created_at, token_last_used_at
               FROM app_user WHERE api_token_sha256 IS NOT NULL
               ORDER BY token_created_at DESC"""
        )
        return [{"label": r[0], "username": r[1], "active": r[2],
                 "created_at": r[3], "last_used_at": r[4]} for r in cur.fetchall()]


# --------------------------------------------------------------------------- #
# 稽核
# --------------------------------------------------------------------------- #
def audit(action: str, target: str | None = None, detail: str | None = None,
          actor: str | None = None) -> None:
    """寫一筆稽核紀錄。稽核失敗不應讓主要操作失敗，但會把例外吞掉後忽略。"""
    try:
        who = actor or current_actor()
        ip = request.headers.get("X-Forwarded-For", request.remote_addr or "") if request else None
        with pg.transaction() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO audit_log (actor, action, target, detail, ip) VALUES (%s,%s,%s,%s,%s)",
                (who, action, target, detail, (ip or "").split(",")[0].strip() or None),
            )
    except Exception:  # 稽核不可阻斷臨床操作
        pass


# --------------------------------------------------------------------------- #
# 請求層
# --------------------------------------------------------------------------- #
def current_user() -> dict | None:
    return session.get(SESSION_KEY)


def current_actor() -> str | None:
    """目前操作者：瀏覽器登入的帳號，或 API token 的標籤。"""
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
    """瀏覽器頁面：未登入導向登入頁。"""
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
    """API：需要 Authorization: Bearer <token>。"""
    @wraps(view)
    def wrapped(*args, **kwargs):
        header = request.headers.get("Authorization", "")
        token = header[7:].strip() if header.lower().startswith("bearer ") else ""
        actor = verify_token(token)
        if not actor:
            audit("api_auth_failed", detail="invalid or missing bearer token", actor="unknown")
            abort(401, "需要有效的裝置 token。")
        g.api_actor = actor
        return view(*args, **kwargs)
    return wrapped
