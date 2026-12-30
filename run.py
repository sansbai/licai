"""启动入口：初始化数据库、挑一个空闲端口、打开浏览器。"""
from __future__ import annotations

import os
import socket
import sys
import threading
import webbrowser

import uvicorn

from app import db, paths
from app.api import app as fastapi_app

HOST = "127.0.0.1"
BASE_PORT = 8765


def pick_port(start: int = BASE_PORT, tries: int = 30) -> int:
    for offset in range(tries):
        port = start + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            if sock.connect_ex((HOST, port)) != 0:
                return port
    return start


def main() -> None:
    db.init_db()
    port = pick_port()
    url = f"http://{HOST}:{port}/"
    print("=" * 52)
    print("  流水账本已启动")
    print(f"  地址：{url}")
    print(f"  数据：{paths.data_dir()}")
    print("  这个黑窗口不要关，关掉服务就停了")
    print("=" * 52)
    if not os.environ.get("LIUSHUI_NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        # 显式指定 loop / http，不让 uvicorn 运行时去探测模块：
        # 打包成 exe 后那些探测会失败，源码运行则没有区别。
        uvicorn.run(fastapi_app, host=HOST, port=port, log_level="warning",
                    loop="asyncio", http="h11")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        import traceback

        traceback.print_exc()
        print("\n启动失败，请把上面的错误信息发给维护者。")
        try:
            input("按回车键关闭...")
        except (EOFError, RuntimeError):
            pass
        sys.exit(1)


if __name__ == "__main__":
    sys.exit(main())
