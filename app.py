"""網站啟動入口：部署時由 waitress 提供服務。"""
import os

from flask import Flask
from modules.blueprints import create_app

app: Flask = create_app()


if __name__ == "__main__":
    from waitress import serve
    from modules.blueprints.analysis.video.routes import MAX_VIDEO_UPLOAD_BYTES

    options = {}
    if app.config["REQUIRE_HTTPS"]:
        options.update(trusted_proxy=os.getenv("WEB_TRUSTED_PROXY", "127.0.0.1"),
                       trusted_proxy_headers={"x-forwarded-for", "x-forwarded-proto"})
    serve(app, host=os.getenv("WEB_HOST", "127.0.0.1"),
          port=int(os.getenv("WEB_PORT", "5000")), threads=int(os.getenv("WEB_THREADS", "8")),
          max_request_body_size=MAX_VIDEO_UPLOAD_BYTES, **options)
