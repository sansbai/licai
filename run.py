"""启动入口：初始化数据库、挑一个空闲端口、打开浏览器。"""
from __future__ import annotations

import socket
import sys
import threading
import webbrowser

import uvicorn

from app import db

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
    print("  这个黑窗口不要关，关掉服务就停了")
    print("=" * 52)
    threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        uvicorn.run("app.api:app", host=HOST, port=port, log_level="warning")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    sys.exit(main())
