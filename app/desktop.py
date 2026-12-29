"""桌面入口：一个进程拉起后端 + 前端 + 窗口（PyWebView）。

这是**打包 exe 的唯一入口**。
    run.py      浏览器模式，用 subprocess 起两个进程，打包后不可用
    desktop.py  单进程三线程，PyInstaller 就是打这个

线程分工：
    主线程       PyWebView 窗口（GUI 必须在主线程）
    后台线程 1   后端 FastAPI（uvicorn）
    后台线程 2   前端 Flask

窗口加载 http://127.0.0.1:<fe_port>/，所以 index.html / app.css / app.js
一行都不用改，样式与原型 100% 一致。

单独运行：
    python desktop.py
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time
import traceback
from pathlib import Path

from paths import app_root, resource, resource_root

# 打包后 sys.path 里没有 app/ 目录，必须手动补上，
# 否则 backend.* / frontend.* 都导入不到。
for _p in (str(resource_root()), str(app_root())):
    if _p not in sys.path:
        sys.path.insert(0, _p)


# ----------------------------------------------------------------------
def _log_path() -> Path:
    return app_root() / "archdoc-error.log"


def _write_crash_log(text: str) -> None:
    try:
        _log_path().write_text(text, encoding="utf-8")
    except OSError:
        pass


def _show_fatal(message: str) -> None:
    """GUI 模式下没有控制台，用系统弹窗告诉使用者发生了什么。"""
    print(message, file=sys.stderr)
    try:
        import tkinter
        from tkinter import messagebox

        root = tkinter.Tk()
        root.withdraw()
        messagebox.showerror(
            "ArchDoc 启动失败",
            f"{message}\n\n详细堆栈已写入：\n{_log_path()}",
        )
        root.destroy()
    except Exception:  # noqa: BLE001 - 连 tkinter 都不可用时只能靠日志
        pass


# ----------------------------------------------------------------------
def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_port(port: int, timeout: float = 20.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.25):
                return True
        except OSError:
            time.sleep(0.08)
    return False


# ----------------------------------------------------------------------
def start_backend(port: int) -> int:
    """后台线程跑 uvicorn。"""
    import uvicorn

    from backend.api.server import create_app

    config = uvicorn.Config(
        create_app(),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        access_log=False,
    )
    server = uvicorn.Server(config)

    def _run() -> None:
        try:
            server.run()
        except Exception:  # noqa: BLE001
            _write_crash_log("后端线程异常:\n" + traceback.format_exc())

    threading.Thread(target=_run, name="archdoc-backend", daemon=True).start()

    if not _wait_port(port):
        raise RuntimeError(f"后端未能在 127.0.0.1:{port} 启动")
    return port


def start_frontend(port: int, api_port: int) -> int:
    """后台线程跑 Flask。必须在 import 前设置后端地址。"""
    os.environ["ARCHDOC_BACKEND"] = f"http://127.0.0.1:{api_port}"

    from frontend.app import app as flask_app

    def _run() -> None:
        try:
            flask_app.run(host="127.0.0.1", port=port, threaded=True,
                          use_reloader=False, debug=False)
        except Exception:  # noqa: BLE001
            _write_crash_log("前端线程异常:\n" + traceback.format_exc())

    threading.Thread(target=_run, name="archdoc-frontend", daemon=True).start()

    if not _wait_port(port):
        raise RuntimeError(f"前端未能在 127.0.0.1:{port} 启动")
    return port


# ----------------------------------------------------------------------
def _pick_gui() -> str | None:
    """选择 WebView 后端。

    Windows 上 pywebview 默认走 WinForms（edgechromium），依赖 pythonnet + .NET，
    环境稍有不匹配就会报 "Failed to resolve Python.Runtime.Loader.Initialize"。

    Qt 后端自带 Chromium：
        - 不依赖 .NET / WebView2
        - CSS 支持与 Chrome 一致，样式与原型完全对齐
    所以只要装了 Qt WebEngine 就优先用它；没装才交给 pywebview 自己挑。
    """
    forced = os.environ.get("ARCHDOC_WEBVIEW_GUI")
    if forced:
        print(f"[ArchDoc] 渲染后端  由 ARCHDOC_WEBVIEW_GUI 指定为 {forced}")
        return forced

    tried: list[str] = []
    found_qt: str | None = None
    for mod in ("PyQt6.QtWebEngineWidgets", "PySide6.QtWebEngineWidgets",
                "PyQt5.QtWebEngineWidgets"):
        try:
            __import__(mod)
            found_qt = mod
            break
        except Exception as exc:  # noqa: BLE001 - 缺哪个就试下一个
            tried.append(f"{mod} → {type(exc).__name__}: {exc}")

    # pywebview 的 Qt 后端通过 qtpy 做绑定适配，光有 PyQt6 还不够
    if found_qt:
        try:
            __import__("qtpy")
            qtpy_missing = False
        except Exception:  # noqa: BLE001
            qtpy_missing = True

        if qtpy_missing:
            print(f"[ArchDoc] 渲染后端  qt（检测到 {found_qt}）")
            print("[ArchDoc] ⚠ 缺少 qtpy，pywebview 的 Qt 后端需要它。请执行：")
            print("           pip install qtpy")
        else:
            print(f"[ArchDoc] 渲染后端  qt（检测到 {found_qt} + qtpy）")
        return "qt"

    print("[ArchDoc] 渲染后端  未找到 Qt WebEngine，回退到 pywebview 默认（Windows 上是 WinForms）")
    for line in tried:
        print(f"           {line}")
    print("[ArchDoc] 若要启用 Qt 后端，在同一个虚拟环境里执行：")
    print("           pip install qtpy PyQt6 PyQt6-WebEngine")
    # 让 pythonnet 走 CoreCLR，能绕过一部分 netfx 加载失败
    os.environ.setdefault("PYTHONNET_RUNTIME", "coreclr")
    return None


def _fallback_to_browser(url: str) -> int:
    """桌面窗口起不来时的兜底：用系统浏览器打开，服务继续跑。

    宁可少一个窗口外壳，也不要让使用者对着一行报错什么都看不到。
    """
    import webbrowser

    try:
        webbrowser.open(url)
    except Exception:  # noqa: BLE001
        pass
    print(f"[ArchDoc] 已改用系统浏览器打开：{url}")
    print("[ArchDoc] 按 Ctrl+C 退出")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        return 0


def _prepare_qt_env() -> None:
    """QtWebEngine 在虚拟机 / 远程桌面 / 无独显机器上拿不到 GL 上下文，
    会刷出这类日志并可能白屏：

        Failed to create GLES3 context, fallback to GLES2
        ContextResult::kFatalFailure: Failed to create shared context

    这里关掉 GPU、改走软件合成。

    注意两件事：
    1. 不要同时写 --disable-gpu 和 --use-gl=swiftshader，两者语义冲突，
       Qt 会警告「is set with --disable-gpu. Expect troubles!」。
    2. 页面是纯 HTML/CSS，不用 WebGL，所以关掉 GPU 完全够用；
       真需要 GPU 渲染时才用 --use-angle=swiftshader --enable-unsafe-swiftshader（且不要 --disable-gpu）。

    自定义：设 ARCHDOC_CHROMIUM_FLAGS 覆盖。
    """
    default_flags = " ".join([
        "--disable-gpu",
        "--disable-gpu-compositing",
        "--no-sandbox",
        "--disable-dev-shm-usage",
    ])
    os.environ.setdefault(
        "QTWEBENGINE_CHROMIUM_FLAGS",
        os.environ.get("ARCHDOC_CHROMIUM_FLAGS", default_flags),
    )
    # Qt 自己也别用硬件 OpenGL；WARP 是 Windows 上的软件 D3D 后备
    os.environ.setdefault("QT_OPENGL", "software")
    os.environ.setdefault("QT_ANGLE_PLATFORM", "warp")


def _self_check(url: str, timeout: float = 10.0) -> tuple[bool, str]:
    """打开窗口前先确认页面真能取到。

    白屏有两大类原因：服务没返回页面，或窗口渲染失败。
    先在这里把前者排除掉，剩下的才好判断。
    """
    import urllib.error
    import urllib.request

    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            body = resp.read(4000)
            ok = resp.status == 200 and len(body) > 500
            head = body[:120].decode("utf-8", errors="replace").replace("\n", " ")
            return ok, f"HTTP {resp.status} · {len(body)} 字节 · 开头：{head[:80]}"
    except urllib.error.HTTPError as exc:
        return False, f"HTTP {exc.code}：{exc.reason}"
    except Exception as exc:  # noqa: BLE001
        return False, f"{type(exc).__name__}: {exc}"


def _screen_logical_size() -> tuple[int, int]:
    """返回屏幕的**逻辑**尺寸（与 Qt 坐标系一致）。

    直接写死 1500x940 在高 DPI 或小屏机器上会超出屏幕：
    标题栏被顶到屏幕外，表现为「窗口很大 / 拖不动 / 看不到最小化关闭按钮」。
    Qt 用的是逻辑像素，所以必须按 DPI 折算，不能直接用物理分辨率。
    """
    try:
        import tkinter

        root = tkinter.Tk()
        root.withdraw()
        pw = root.winfo_screenwidth()
        ph = root.winfo_screenheight()
        try:
            dpi = root.winfo_fpixels("1i") or 96.0
        except Exception:  # noqa: BLE001
            dpi = 96.0
        root.destroy()
        scale = dpi / 96.0 if dpi else 1.0
        return int(pw / scale), int(ph / scale)
    except Exception:  # noqa: BLE001 - 取不到就退回保守尺寸
        return 1280, 800


def _window_geometry() -> dict:
    """算一个保证能放进屏幕的窗口几何。

    可用环境变量 ARCHDOC_WINDOW_SIZE=1280x800 强制指定。
    """
    forced = os.environ.get("ARCHDOC_WINDOW_SIZE", "").strip()
    if "x" in forced:
        try:
            w, h = (int(x) for x in forced.lower().split("x", 1))
            return {"width": w, "height": h}
        except ValueError:
            pass

    sw, sh = _screen_logical_size()
    # 留出任务栏与边框的余量；至少 900x600，避免小屏上被压得没法用
    width = max(900, min(1500, int(sw * 0.88)))
    height = max(600, min(940, int(sh * 0.84)))
    width = min(width, sw - 40) if sw > 940 else width
    height = min(height, sh - 80) if sh > 680 else height

    x = max(0, (sw - width) // 2)
    y = max(0, (sh - height) // 2)
    return {
        "width": width,
        "height": height,
        "x": x,
        "y": y,
        "min_size": (max(760, int(width * 0.55)), max(520, int(height * 0.55))),
    }


# ----------------------------------------------------------------------
def main() -> int:
    _prepare_qt_env()

    try:
        import webview
    except ImportError:
        msg = ("缺少 pywebview。请先安装：\n"
               "    pip install -r requirements-all.txt\n"
               "或用浏览器模式启动：python run.py")
        print(msg, file=sys.stderr)
        _show_fatal(msg)
        return 2

    from frontend.desktop_api import DesktopApi

    api_port = _free_port()
    fe_port = _free_port()

    print(f"[ArchDoc] 后端 API  http://127.0.0.1:{api_port}")
    print(f"[ArchDoc] 前端页面  http://127.0.0.1:{fe_port}")

    start_backend(api_port)
    start_frontend(fe_port, api_port)

    from backend.settings import get_settings
    settings = get_settings()
    print(f"[ArchDoc] 产物目录  {settings.runtime.output_path}")

    url = f"http://127.0.0.1:{fe_port}/"
    gui = _pick_gui()
    # 打开窗口前先确认页面取得到
    ok, detail = _self_check(url)
    print(f"[ArchDoc] 页面自检  {'通过' if ok else '失败'} · {detail}")

    if not ok:
        text = f"前端页面无法访问：{detail}\nURL: {url}"
        _write_crash_log(text + "\n")
        _show_fatal(
            "前端页面没有正常返回，窗口会是白屏，因此没有打开。\n\n"
            f"自检结果：{detail}\n\n"
            "请把终端里 Flask 启动那几行发回排查。"
        )
        return _fallback_to_browser(url)

    geom = _window_geometry()
    print(f"[ArchDoc] 窗口尺寸  {geom['width']}x{geom['height']}"
          f" @ ({geom.get('x', 'auto')}, {geom.get('y', 'auto')})")

    api = DesktopApi()
    window = webview.create_window(
        "ArchDoc — 陌生代码库架构文档生成系统",
        url=url,
        js_api=api,
        resizable=True,
        frameless=False,
        text_select=True,
        **geom,
    )

    def _mark_ready(reason: str) -> None:
        if not api.ready.is_set():
            api.ready.set()
            print(f"[ArchDoc] 页面渲染  正常（{reason}）")

    # 最可靠的完成信号来自 Python 侧：页面加载完成事件。
    # 之前只靠 JS 回调判断，而 pywebview 是在页面加载后才注入 window.pywebview.api，
    # JS 里立刻调用时桥还不存在 → 信号丢失 → 窗口被误判成白屏。
    try:
        window.events.loaded += lambda: _mark_ready("已触发 loaded 事件")
    except Exception:  # noqa: BLE001 - 事件 API 不可用就只靠 JS 回调
        print("[ArchDoc] 警告：无法监听 loaded 事件，改用 JS 握手判断")

    # 看门狗只做「提示」，绝不关窗口。
    # 关掉一个其实正常的窗口，比留一个可能是白屏的窗口糟糕得多。
    def _watch_render() -> None:
        wait_s = float(os.environ.get("ARCHDOC_RENDER_TIMEOUT", "30"))
        if api.ready.wait(wait_s):
            return
        print(f"[ArchDoc] ⚠ {wait_s:.0f} 秒内未收到渲染信号，窗口可能是空白的。")
        print("[ArchDoc]   已同时在浏览器中打开同一地址，窗口保持不动；")
        print("[ArchDoc]   若窗口正常显示，忽略这条提示即可。")
        try:
            import webbrowser

            webbrowser.open(url)
        except Exception:  # noqa: BLE001
            pass

    threading.Thread(target=_watch_render, name="archdoc-render-watch",
                     daemon=True).start()

    debug = bool(os.environ.get("ARCHDOC_DESKTOP_DEBUG"))
    try:
        if gui:
            webview.start(gui=gui, debug=debug)
        else:
            webview.start(debug=debug)
    except Exception as exc:  # noqa: BLE001 - 窗口起不来不能连累已启动的服务
        text = traceback.format_exc()
        _write_crash_log(text)
        hint = (
            "桌面窗口启动失败，已改用系统浏览器。\n\n"
            f"原因：{type(exc).__name__}: {exc}\n\n"
            "彻底修复二选一：\n"
            "  1) 在虚拟环境里装 Qt 后端：\n"
            "     pip install qtpy PyQt6 PyQt6-WebEngine\n"
            "  2) 安装 .NET Desktop Runtime 8.0，并设 PYTHONNET_RUNTIME=coreclr"
        )
        _show_fatal(hint)
        return _fallback_to_browser(url)

    # 窗口正常关闭（用户点的叉）→ 进程退出，后台线程随之结束
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:  # noqa: BLE001 - 打包后没有控制台，必须留下痕迹
        text = traceback.format_exc()
        _write_crash_log(text)
        _show_fatal("ArchDoc 初始化时发生未捕获异常。")
        raise SystemExit(1)
