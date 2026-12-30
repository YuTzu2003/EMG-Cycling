import os
import socket
from flask import Flask
from modules.blueprints import create_app

app: Flask = create_app()

if __name__ == "__main__":
    from waitress import serve
    from modules.blueprints.analysis.video.routes import MAX_VIDEO_UPLOAD_BYTES
    from modules.services.worker_process import managed_worker

    host, port = os.getenv("WEB_HOST", "127.0.0.1"), int(os.getenv("WEB_PORT", "5000"))
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1" if host == "0.0.0.0" else host, port)) == 0:
            raise SystemExit(f"連接埠 {port} 已有網站在執行，請先停止背景執行的網站。")

    options = {}
    if app.config["REQUIRE_HTTPS"]:
        options.update(trusted_proxy=os.getenv("WEB_TRUSTED_PROXY", "127.0.0.1"),trusted_proxy_headers={"x-forwarded-for", "x-forwarded-proto"})
    with managed_worker():
        serve(app, host=host, port=port, threads=int(os.getenv("WEB_THREADS", "8")),max_request_body_size=MAX_VIDEO_UPLOAD_BYTES, **options)
