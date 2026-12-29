"""前端（Flask，默认 127.0.0.1:5000）。

职责只有三件：
1. 提供单页应用；
2. 把浏览器的 /api/* 请求转发给后端（跨进程、跨端口，真正做到前后端分离）；
3. 提供导出文件的下载转发。

前端不含任何分析逻辑，也不直接访问 data/ 目录。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import httpx
from flask import Flask, Response, render_template, request, send_from_directory
from werkzeug.exceptions import HTTPException

# 单独运行本文件时（python frontend/app.py），sys.path[0] 是 frontend/，
# 找不到 app/paths.py。补上父目录，保证两种启动方式都能 import。
_APP_DIR = Path(__file__).resolve().parent.parent
if str(_APP_DIR) not in sys.path:
    sys.path.insert(0, str(_APP_DIR))

from paths import resource  # noqa: E402

BACKEND = os.environ.get("ARCHDOC_BACKEND", "http://127.0.0.1:8000")

# 允许透传的响应头
PASS_HEADERS = ("content-type", "content-disposition", "content-length")


def create_app() -> Flask:
    # 打包后 templates/static 会被解到 sys._MEIPASS/frontend/ 下，
    # 必须显式指定绝对路径，否则 Flask 会按模块位置去找而找不到。
    template_dir = resource("frontend", "templates")
    static_dir = resource("frontend", "static")

    app = Flask(__name__,
                static_folder=str(static_dir),
                template_folder=str(template_dir))
    app.config["JSON_AS_ASCII"] = False

    @app.get("/")
    def index() -> str:
        return render_template("index.html")

    @app.get("/favicon.ico")
    def favicon():
        return Response(status=204)

    # ------------------------------------------------------------------
    # API 反向代理：浏览器同源访问前端，前端再调后端
    # ------------------------------------------------------------------
    @app.route("/api/<path:path>", methods=["GET", "POST", "PUT", "DELETE"])
    def proxy(path: str):
        url = f"{BACKEND}/api/{path}"
        try:
            with httpx.Client(timeout=120.0) as cli:
                resp = cli.request(
                    method=request.method,
                    url=url,
                    params=request.args,
                    content=request.get_data(),
                    headers={"Content-Type": request.headers.get("Content-Type", "application/json")},
                )
        except httpx.ConnectError:
            return Response(
                '{"error":"后端未启动","detail":"请先运行 backend/api/server.py"}',
                status=502, mimetype="application/json")
        except httpx.TimeoutException:
            return Response('{"error":"后端响应超时"}', status=504,
                            mimetype="application/json")

        headers = {k: v for k, v in resp.headers.items() if k.lower() in PASS_HEADERS}
        return Response(resp.content, status=resp.status_code, headers=headers)

    # ------------------------------------------------------------------
    @app.errorhandler(HTTPException)
    def handle_http_error(exc: HTTPException):
        return Response(
            f'{{"error":"{exc.name}","status":{exc.code}}}',
            status=exc.code or 500, mimetype="application/json")

    @app.errorhandler(Exception)
    def handle_error(exc: Exception):
        app.logger.exception("frontend error")
        return Response(f'{{"error":"{type(exc).__name__}","detail":"{exc}"}}',
                        status=500, mimetype="application/json")

    return app


app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("ARCHDOC_FRONTEND_PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False)
