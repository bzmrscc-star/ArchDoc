"""一键启动（浏览器模式）：后端 API + 前端，两个进程两个端口。

用法（在工作区根目录，用虚拟环境）：
    .\.venv\Scripts\python app\run.py

也可以分别启动（在 app/ 目录下）：
    python -m uvicorn backend.api.server:app --port 8000
    python frontend/app.py
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent          # = ...\app


def _wait_port(url: str, timeout: float = 25.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=1.0):
                return True
        except Exception:  # noqa: BLE001 - 连不上就再等
            time.sleep(0.2)
    return False


def main() -> int:
    # 版本闸门：项目用 `from __future__ import annotations`，3.9 也能跑；
    # 低于 3.9 才真的不行（语法层面）。
    if sys.version_info < (3, 9):
        print(f"[ArchDoc] 需要 Python 3.9 及以上，当前是 {sys.version.split()[0]}")
        print("[ArchDoc] 建议用虚拟环境启动：")
        print(r"           .\.venv\Scripts\python app\run.py")
        return 2
    if sys.version_info < (3, 10):
        print(f"[ArchDoc] 提示：当前 Python {sys.version.split()[0]}，"
              f"可以运行；文档推荐 3.10+。")

    api_port = os.environ.get("ARCHDOC_API_PORT", "8000")
    fe_port = os.environ.get("ARCHDOC_FRONTEND_PORT", "5000")

    env = {**os.environ, "ARCHDOC_API_PORT": api_port, "PYTHONPATH": str(ROOT)}

    print(f"[ArchDoc] 解释器    {sys.executable}")
    print(f"[ArchDoc] 后端 API  http://127.0.0.1:{api_port}")
    print(f"[ArchDoc] 前端界面  http://127.0.0.1:{fe_port}")
    print("[ArchDoc] Ctrl+C 停止")

    backend = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "backend.api.server:app",
         "--host", "127.0.0.1", "--port", api_port],
        cwd=ROOT, env=env,
    )
    frontend = subprocess.Popen(
        # cwd 已经是 app/，这里只能是 frontend/app.py；
        # 之前写成 app/frontend/app.py，会拼成 app/app/frontend/app.py 而找不到文件。
        [sys.executable, str(ROOT / "frontend" / "app.py")],
        cwd=ROOT, env={**env, "ARCHDOC_BACKEND": f"http://127.0.0.1:{api_port}",
                       "ARCHDOC_FRONTEND_PORT": fe_port},
    )

    try:
        if not _wait_port(f"http://127.0.0.1:{api_port}/api/health"):
            print("[ArchDoc] ⚠ 后端未能启动，请看上面的报错")
        elif not _wait_port(f"http://127.0.0.1:{fe_port}/"):
            print("[ArchDoc] ⚠ 前端未能启动，请看上面的报错")
        else:
            print(f"[ArchDoc] 就绪，浏览器打开 http://127.0.0.1:{fe_port}/")
        backend.wait()
    except KeyboardInterrupt:
        pass
    finally:
        for p in (frontend, backend):
            if p.poll() is None:
                p.terminate()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
