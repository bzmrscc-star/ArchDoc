"""桌面端 JS 桥（PyWebView 专用）。

放在 frontend/ 下是刻意的：这是「前端宿主」的能力，不是后端的分析能力。
浏览器里访问时不会用到本模块；只有 desktop.py 启动窗口时才注入。

作用：把「点击导出」从浏览器的下载行为，变成「Python 直接打开本地文件」——
桌面应用里更符合直觉，也绕开 WebView 对下载处理的差异。
"""
from __future__ import annotations

import os
import platform
import subprocess
import threading
from pathlib import Path

from backend.settings import get_settings

# 导出类型 → 文件名（与 services/exporter.py 的落盘位置一致）
EXPORT_FILES = {
    "docx": "architecture.docx",
    "md": "architecture.md",
    "callgraph": "callgraph.json",
    "dot": "callgraph.dot",
    "contra-md": "contradictions.md",
    "contra-docx": "contradictions.docx",
}


def _open_path(path: Path) -> None:
    """用系统默认程序打开文件或目录。跨平台。"""
    system = platform.system()
    if system == "Windows":
        os.startfile(str(path))  # noqa: S606 - 本地桌面应用，路径来自自身产物
    elif system == "Darwin":
        subprocess.Popen(["open", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path)])


class DesktopApi:
    """pywebview 的 js_api 对象。前端通过 window.pywebview.api.* 调用。"""

    def __init__(self) -> None:
        self.settings = get_settings()
        # 前端 JS 跑起来后会调 frontend_ready()，用它判断「窗口到底是渲染成功还是白屏」
        self.ready = threading.Event()

    # ------------------------------------------------------------------
    def frontend_ready(self) -> dict:
        """前端 JS 已执行到这一步，说明页面确实渲染出来了。"""
        self.ready.set()
        return {"ok": True}

    def export_file(self, task_id: str, kind: str) -> dict:
        """导出并打开。返回 {ok, path, error}。"""
        filename = EXPORT_FILES.get(kind)
        if not filename:
            return {"ok": False, "error": f"不支持的导出类型: {kind}"}

        path = Path(self.settings.runtime.output_path) / filename
        if not path.exists():
            return {"ok": False, "error": f"文件不存在：{filename}，请先完成任务"}

        try:
            _open_path(path)
        except OSError as exc:
            return {"ok": False, "error": f"无法打开文件：{exc}"}
        return {"ok": True, "path": str(path)}

    # ------------------------------------------------------------------
    def pick_directory(self, initial: str = "") -> dict:
        """弹出系统目录选择框（桌面模式专用）。

        浏览器模式拿不到绝对路径（`<input type=file>` 出于安全只给相对路径），
        所以这个能力只能由桌面壳提供。
        """
        try:
            import webview
        except ImportError:
            return {"ok": False, "error": "当前不是桌面模式"}

        windows = webview.windows
        if not windows:
            return {"ok": False, "error": "窗口尚未就绪"}

        try:
            picked = windows[0].create_file_dialog(
                webview.FOLDER_DIALOG,
                directory=initial or str(self.settings.runtime.output_path),
                allow_multiple=False,
            )
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        if not picked:
            return {"ok": False, "error": "用户取消"}
        path = picked[0] if isinstance(picked, (list, tuple)) else picked
        return {"ok": True, "path": str(path)}

    def open_output_dir(self) -> dict:
        """打开产物目录。"""
        path = Path(self.settings.runtime.output_path)
        try:
            _open_path(path)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(path)}

    def open_data_dir(self) -> dict:
        path = Path(self.settings.runtime.data_path)
        try:
            _open_path(path)
        except OSError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "path": str(path)}

    # ------------------------------------------------------------------
    def app_info(self) -> dict:
        """供前端识别「当前跑在桌面窗口里」。"""
        return {
            "desktop": True,
            "platform": platform.system(),
            "outputDir": str(self.settings.runtime.output_path),
            "dataDir": str(self.settings.runtime.data_path),
        }
