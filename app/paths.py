"""路径解析：区分「打包后」与「源码运行」两种形态。

两个根目录，用途不同，绝不能混：

    resource_root()  只读资源：templates / static / schema / grammar
                     打包后指向 PyInstaller 的临时解包目录（sys._MEIPASS），
                     该目录在进程退出后会被清理，不能往里写东西。

    app_root()       可写目录：data/ 与 output/
                     打包后指向 exe 所在目录，源码运行时指向 app/。
                     产物必须落在使用者能找到、且不会被清理的地方，
                     所以绝对不能用 _MEIPASS。
"""
from __future__ import annotations

import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打包后的可执行文件里。"""
    return bool(getattr(sys, "frozen", False))


def resource_root() -> Path:
    """只读资源的根目录。"""
    if is_frozen():
        meipass = getattr(sys, "_MEIPASS", None)
        if meipass:
            return Path(meipass)
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def app_root() -> Path:
    """可写目录（data/、output/）的根目录。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def resource(*parts: str) -> Path:
    return resource_root().joinpath(*parts)
