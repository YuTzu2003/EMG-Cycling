import os

from flask import Flask
from modules.blueprints import create_app

app: Flask = create_app()


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000, debug=os.getenv("WEB_DEBUG") == "1")
