"""Accounts, sign-in and the two roles.

  user     can look at everything and download (pages, viewer, analysis, compare, SQL, downloads)
  manager  can also bring data in (upload, process again), change it (notes, offsets), delete it,
           and manage the accounts

Nothing but the sign-in page is served without an account. Passwords are stored salted and
hashed (never as text). The sign-in is kept in a signed cookie; changing a password or switching
an account off ends that account's open sessions at their next request."""
import hashlib
import re
import secrets
from datetime import timedelta

from flask import (abort, flash, g, jsonify, redirect, render_template, request, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

import config
from . import db, jobs

ROLES = ("manager", "user")
ROLE_NAME = {"manager": "Manager", "user": "User"}
# pages and calls only a manager may use (names of the functions in web.py and below)
MANAGER_ONLY = {"upload_page", "api_upload", "api_reprocess", "api_notes", "api_offsets", "api_delete",
                "users_page", "users_add", "users_update", "users_delete"}
PUBLIC = {"static", "login_page", "login_post", "setup_page", "setup_post", "logout"}
USERNAME = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
MIN_PASSWORD = 8
MAX_TRIES, TRY_WINDOW_S = 5, 300

TABLE_SQL = """
CREATE TABLE IF NOT EXISTS app_user (
    id            serial PRIMARY KEY,
    username      text NOT NULL UNIQUE,
    full_name     text NOT NULL DEFAULT '',
    role          text NOT NULL CHECK (role IN ('manager', 'user')),
    password_hash text NOT NULL,
    active        boolean NOT NULL DEFAULT true,
    created_at    timestamptz NOT NULL DEFAULT now(),
    last_login    timestamptz
);
DO $$ BEGIN
  IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'emg_ro') THEN
    REVOKE ALL ON app_user FROM emg_ro;      -- the SQL page must not read the accounts
  END IF;
END $$;
"""


def ensure_table():
    db.ex(TABLE_SQL)


def secret_key():
    """The key that signs the sign-in cookie: EMGDS_SECRET, or a file made on the first start."""
    if config.SECRET:
        return config.SECRET
    f = config.SECRET_FILE
    if not f.exists():
        f.write_text(secrets.token_hex(32), encoding="ascii")
    return f.read_text(encoding="ascii").strip()


def _stamp(u):
    return hashlib.sha256(u["password_hash"].encode()).hexdigest()[:16]


def check_username(name):
    name = (name or "").strip().lower()
    if not USERNAME.match(name):
        raise ValueError("The user name must be 3 to 32 characters: small letters, digits, dot, dash or underscore.")
    return name


def check_password(pw, again=None):
    if len(pw or "") < MIN_PASSWORD:
        raise ValueError(f"The password must be at least {MIN_PASSWORD} characters long.")
    if again is not None and pw != again:
        raise ValueError("The two passwords are not the same.")
    return pw


def create_user(username, password, role, full_name=""):
    username = check_username(username)
    check_password(password)
    if role not in ROLES:
        raise ValueError("Unknown role.")
    if db.q1("SELECT 1 AS x FROM app_user WHERE username=%s", (username,)):
        raise ValueError(f"The user name {username} is already taken.")
    db.ex("INSERT INTO app_user (username, full_name, role, password_hash) VALUES (%s, %s, %s, %s)",
          (username, (full_name or "").strip()[:80], role, generate_password_hash(password)))
    return username


def set_password(user_id, password):
    db.ex("UPDATE app_user SET password_hash=%s WHERE id=%s", (generate_password_hash(check_password(password)), user_id))


def _tries_key(username):
    return f"{config.REDIS_PREFIX}signin:{username}:{request.remote_addr}"


def _too_many(username):
    try:
        return int(jobs.r().get(_tries_key(username)) or 0) >= MAX_TRIES
    except Exception:
        return False


def _count_try(username, ok):
    try:
        r = jobs.r()
        if ok:
            r.delete(_tries_key(username))
        else:
            r.incr(_tries_key(username))
            r.expire(_tries_key(username), TRY_WINDOW_S)
    except Exception:
        pass


def _local():
    return request.remote_addr in ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def _safe_next(url):
    return url if url and url.startswith("/") and not url.startswith("//") and "\\" not in url else "/"


def _token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


def _check_token():
    if not secrets.compare_digest(request.form.get("csrf", ""), session.get("csrf", "-")):
        abort(400, "The form has expired. Go back, reload the page and try again.")


def _sign_in(u):
    session.clear()
    session.permanent = True
    session["uid"], session["stamp"] = u["id"], _stamp(u)
    db.ex("UPDATE app_user SET last_login=now() WHERE id=%s", (u["id"],))


def init(app):
    app.secret_key = secret_key()
    app.config.update(SESSION_COOKIE_NAME="emgds_session", SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                      PERMANENT_SESSION_LIFETIME=timedelta(hours=config.SESSION_HOURS))
    try:
        ensure_table()
    except Exception as e:                                 # PostgreSQL not running yet: tried again at the first request
        print("Accounts table not checked:", str(e).strip().splitlines()[0], flush=True)

    @app.context_processor
    def _ctx():
        u = g.get("user")
        return {"me": u, "is_manager": bool(u and u["role"] == "manager"), "csrf": _token, "ROLE_NAME": ROLE_NAME}

    @app.before_request
    def _gate():
        g.user = None
        ep = request.endpoint
        if ep == "static":
            return None
        api = request.path.startswith("/api/")
        try:
            uid = session.get("uid")
            if uid:
                u = db.q1("SELECT id, username, full_name, role, active, password_hash FROM app_user WHERE id=%s", (uid,))
                if u and u["active"] and session.get("stamp") == _stamp(u):
                    g.user = u
                else:
                    session.clear()
            if ep in PUBLIC:
                return None
            if g.user is None:
                try:
                    empty = not db.q1("SELECT 1 AS x FROM app_user LIMIT 1")
                except Exception:
                    ensure_table()
                    empty = True
                if api:
                    return jsonify(error="Please sign in."), 401
                if empty:
                    return redirect(url_for("setup_page"))
                return redirect(url_for("login_page", next=request.full_path.rstrip("?")))
        except Exception as e:
            msg = "The database cannot be reached, so nobody can sign in: " + str(e).strip().splitlines()[0]
            return (jsonify(error=msg), 503) if api else (render_template("message.html", title="Database not reachable", text=msg), 503)
        if ep in MANAGER_ONLY and g.user["role"] != "manager":
            msg = "Only a manager can do this."
            return (jsonify(error=msg), 403) if api else (render_template("message.html", title="Not allowed", text=msg), 403)
        return None

    # ---------------------------------------------------------------- first manager
    def _no_users():
        return not db.q1("SELECT 1 AS x FROM app_user LIMIT 1")

    @app.get("/setup")
    def setup_page():
        if not _no_users():
            return redirect(url_for("login_page"))
        return render_template("setup.html", local=_local())

    @app.post("/setup")
    def setup_post():
        if not _no_users():
            return redirect(url_for("login_page"))
        if not _local():
            abort(403)
        _check_token()
        try:
            check_password(request.form.get("password", ""), request.form.get("again", ""))
            name = create_user(request.form.get("username"), request.form["password"], "manager", request.form.get("full_name"))
        except ValueError as e:
            flash(str(e), "err")
            return redirect(url_for("setup_page"))
        _sign_in(db.q1("SELECT * FROM app_user WHERE username=%s", (name,)))
        return redirect("/")

    # ---------------------------------------------------------------- sign in / out
    @app.get("/login")
    def login_page():
        if g.user:
            return redirect("/")
        if _no_users():
            return redirect(url_for("setup_page"))
        return render_template("login.html", next=_safe_next(request.args.get("next")))

    @app.post("/login")
    def login_post():
        username = (request.form.get("username") or "").strip().lower()[:64]
        nxt = _safe_next(request.form.get("next"))
        if _too_many(username):
            flash(f"Too many wrong passwords. Wait {TRY_WINDOW_S // 60} minutes and try again.", "err")
            return redirect(url_for("login_page", next=nxt))
        u = db.q1("SELECT * FROM app_user WHERE username=%s", (username,))
        good = check_password_hash(u["password_hash"] if u else generate_password_hash("-"), request.form.get("password", ""))
        if not (u and good and u["active"]):
            _count_try(username, False)
            flash("Wrong user name or password." if not (u and good) else "This account is switched off. Ask a manager.", "err")
            return redirect(url_for("login_page", next=nxt))
        _count_try(username, True)
        _sign_in(u)
        return redirect(nxt)

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login_page"))

    # ---------------------------------------------------------------- own account
    @app.get("/account")
    def account_page():
        return render_template("account.html")

    @app.post("/account/password")
    def account_password():
        _check_token()
        if not check_password_hash(g.user["password_hash"], request.form.get("current", "")):
            flash("The current password is not right.", "err")
            return redirect(url_for("account_page"))
        try:
            check_password(request.form.get("password", ""), request.form.get("again", ""))
            set_password(g.user["id"], request.form["password"])
        except ValueError as e:
            flash(str(e), "err")
            return redirect(url_for("account_page"))
        _sign_in(db.q1("SELECT * FROM app_user WHERE id=%s", (g.user["id"],)))     # keep this browser signed in
        flash("Password changed.", "ok")
        return redirect(url_for("account_page"))

    # ---------------------------------------------------------------- accounts (manager)
    @app.get("/users")
    def users_page():
        return render_template("users.html", users=db.q(
            "SELECT id, username, full_name, role, active, created_at, last_login FROM app_user ORDER BY role, username"))

    @app.post("/users/add")
    def users_add():
        _check_token()
        try:
            name = create_user(request.form.get("username"), request.form.get("password", ""),
                               request.form.get("role", "user"), request.form.get("full_name"))
            flash(f"Account {name} added.", "ok")
        except ValueError as e:
            flash(str(e), "err")
        return redirect(url_for("users_page"))

    def _other(uid):
        u = db.q1("SELECT * FROM app_user WHERE id=%s", (uid,))
        if not u:
            abort(404)
        return u

    @app.post("/users/<int:uid>/update")
    def users_update(uid):
        _check_token()
        u, what = _other(uid), request.form.get("what")
        mine = u["id"] == g.user["id"]
        try:
            if what == "password":
                set_password(uid, request.form.get("password", ""))
                flash(f"New password set for {u['username']}.", "ok")
            elif what == "name":
                db.ex("UPDATE app_user SET full_name=%s WHERE id=%s", ((request.form.get("full_name") or "").strip()[:80], uid))
                flash(f"Name of {u['username']} changed.", "ok")
            elif what in ("role", "active") and mine:      # so there is always a manager who can sign in
                raise ValueError("You cannot change your own role or switch your own account off. Ask another manager.")
            elif what == "role":
                role = request.form.get("role")
                if role not in ROLES:
                    raise ValueError("Unknown role.")
                db.ex("UPDATE app_user SET role=%s WHERE id=%s", (role, uid))
                flash(f"{u['username']} is now: {ROLE_NAME[role]}.", "ok")
            elif what == "active":
                on = request.form.get("active") == "1"
                db.ex("UPDATE app_user SET active=%s WHERE id=%s", (on, uid))
                flash(f"Account {u['username']} switched {'on' if on else 'off'}.", "ok")
            else:
                abort(400)
        except ValueError as e:
            flash(str(e), "err")
        return redirect(url_for("users_page"))

    @app.post("/users/<int:uid>/delete")
    def users_delete(uid):
        _check_token()
        u = _other(uid)
        if u["id"] == g.user["id"]:
            flash("You cannot delete your own account. Ask another manager.", "err")
        else:
            db.ex("DELETE FROM app_user WHERE id=%s", (uid,))
            flash(f"Account {u['username']} deleted.", "ok")
        return redirect(url_for("users_page"))
