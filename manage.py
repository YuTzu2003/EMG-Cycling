"""建立／管理網站帳號與 Qt 裝置上傳 token。

用法：
    python manage.py create-user --username doctor1 --name 王醫師
    python manage.py set-password --username doctor1
    python manage.py create-token --username doctor1
    python manage.py ingest-emg --csv sample.csv --patient P-001

密碼以互動方式輸入（不會出現在指令或歷史紀錄）。token 只在建立時顯示一次。
"""
from __future__ import annotations

import argparse
import getpass
import json

from modules.services import auth


def _ask_password() -> str:
    first = getpass.getpass("新密碼（至少 8 字元）：")
    second = getpass.getpass("再輸入一次：")
    if first != second:
        raise SystemExit("兩次密碼不一致。")
    return first


def main() -> None:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="command", required=True)

    p = sub.add_parser("create-user", help="建立網站帳號")
    p.add_argument("--username", required=True)
    p.add_argument("--name", default=None)
    p.add_argument("--role", choices=("admin", "user"), default="user")

    p = sub.add_parser("bootstrap-admin", help="建立第一位已啟用的管理員")
    p.add_argument("--username", required=True)
    p.add_argument("--name", default=None)

    p = sub.add_parser("set-password", help="重設密碼")
    p.add_argument("--username", required=True)

    p = sub.add_parser("activate-user", help="審核並啟用網站帳號")
    p.add_argument("--username", required=True)

    p = sub.add_parser("create-token", help="產生裝置上傳 token（只顯示一次）")
    p.add_argument("--username", required=True, help="token 所屬帳號；每個帳號只有一個有效 token")

    sub.add_parser("list-tokens", help="列出所有裝置 token")

    p = sub.add_parser("revoke-token", help="停用某個裝置 token")
    p.add_argument("--username", required=True)

    p = sub.add_parser("ingest-emg", help="匯入 EMG CSV")
    p.add_argument("--csv", required=True)
    p.add_argument("--patient", required=True)
    p.add_argument("--name", default=None)
    p.add_argument("--action", default="ride")
    p.add_argument("--capture-id", default=None)

    args = ap.parse_args()

    if args.command == "create-user":
        auth.create_user(args.username, _ask_password(), args.name, args.role)
        print(f"已建立帳號：{args.username}")
    elif args.command == "bootstrap-admin":
        if any(user["role"] == "admin" for user in auth.list_users()):
            raise SystemExit("已有管理員，請從網頁的使用者管理頁建立其他管理員。")
        auth.create_user(args.username, _ask_password(), args.name, "admin", True)
        print(f"已建立並啟用管理員：{args.username}")
    elif args.command == "set-password":
        if auth.set_password(args.username, _ask_password()):
            print(f"已更新密碼：{args.username}")
        else:
            raise SystemExit("找不到該帳號。")
    elif args.command == "activate-user":
        print("已啟用。" if auth.activate_user(args.username) else "找不到該帳號。")
    elif args.command == "create-token":
        token = auth.create_token(args.username)
        print("裝置 token（請立刻複製，之後無法再顯示）：")
        print(token)
        print(f"\n在 Qt 設定這個 token，上傳時以 Authorization: Bearer <token> 送出。")
    elif args.command == "list-tokens":
        rows = auth.list_tokens()
        if not rows:
            print("（尚無 token）")
        for row in rows:
            state = "啟用" if row["active"] else "已停用"
            print(f"{row['label']:<24} {state:<6} 帳號={row['username'] or '-':<12} "
                  f"最後使用={row['last_used_at'] or '從未'}")
    elif args.command == "revoke-token":
        print("已停用。" if auth.revoke_token(args.username) else "找不到該 token。")
    elif args.command == "ingest-emg":
        from modules.services.pg_ingest import ingest_emg_csv

        summary = ingest_emg_csv(
            args.csv,
            patient_code=args.patient,
            patient_name=args.name,
            action_type=args.action,
            capture_id=args.capture_id,
        )
        print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
