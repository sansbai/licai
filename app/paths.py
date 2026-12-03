"""运行路径：区分「源码运行」和「打包成 exe 运行」两种处境。

打包后的坑在这里：
- sys._MEIPASS 是每次启动临时解压的目录，退出就删。数据库若落在那儿，账目全丢。
  所以可写数据一律放 exe 旁边。
- static/ 是只读资源，反而必须跟着临时目录走，否则页面 404。
- 源码运行时 __file__ 就在项目里，两种路径其实是同一个地方，不用特殊处理。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path


def is_frozen() -> bool:
    """是否运行在 PyInstaller 打出来的 exe 里。"""
    return bool(getattr(sys, "frozen", False))


def app_dir() -> Path:
    """程序所在目录，也是数据落盘的位置。"""
    if is_frozen():
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_dir() -> Path:
    """只读资源（static/）的根目录。"""
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        return Path(meipass)
    return Path(__file__).resolve().parent.parent


def _writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".writable"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        return False


def data_dir() -> Path:
    """可写数据目录。

    优先放程序旁边（用户能直接看到、方便拷走备份）；
    若装在 Program Files 这类没写权限的地方，退到用户目录。

    环境变量 LIUSHUI_DATA_DIR 可以强制指定，专供测试用：
    拿真实账本跑写操作的测试，一不小心就把假数据记进真账里了。
    """
    override = os.environ.get("LIUSHUI_DATA_DIR")
    if override:
        path = Path(override)
        path.mkdir(parents=True, exist_ok=True)
        return path

    primary = app_dir() / "data"
    if _writable(primary):
        return primary
    fallback = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "流水账本" / "data"
    fallback.mkdir(parents=True, exist_ok=True)
    return fallback
