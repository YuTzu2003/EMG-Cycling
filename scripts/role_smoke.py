"""Verify that the web admin page accepts admins and rejects ordinary users."""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from modules.blueprints import create_app
from modules.services import pg


def _set_user(client, user: dict) -> None:
    with client.session_transaction() as browser_session:
        browser_session["auth_user"] = user


def main() -> None:
    with pg.connect() as connection, connection.cursor() as cursor:
        cursor.execute("SELECT user_id, username, display_name FROM app_user WHERE role='admin' AND is_active LIMIT 1")
        row = cursor.fetchone()
    if row is None:
        raise SystemExit("No active admin exists.")
    user_id, username, display_name = row
    app = create_app({"TESTING": True})
    admin_client = app.test_client()
    _set_user(admin_client, {"user_id": user_id, "username": username,
                             "display_name": display_name, "role": "admin"})
    if admin_client.get("/admin/users").status_code != 200:
        raise AssertionError("Admin cannot open the user-management page.")
    user_client = app.test_client()
    _set_user(user_client, {"user_id": -1, "username": "ordinary-test",
                            "display_name": "ordinary-test", "role": "user"})
    if user_client.get("/admin/users").status_code != 403:
        raise AssertionError("Ordinary user can open the user-management page.")
    print("PASS: admin=200; user=403")


if __name__ == "__main__":
    main()
