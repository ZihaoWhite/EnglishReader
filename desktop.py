"""EnglishReader 桌面应用入口（Milestone 4，pywebview 原生窗口壳）。

职责：
1. 在后台线程以 uvicorn 拉起与 `python main.py` 完全相同的 FastAPI 应用
   （优先使用 config.PORT；端口被占用时自动改绑随机空闲端口，双开互不冲突）；
2. 轮询等待端口就绪后创建原生窗口：
   - 标题 "EnglishReader · 本地英文精读"，初始 1280x860，最小 960x600；
   - 支持原生全屏 / 缩放（zoomable）与 macOS Vibrancy 毛玻璃背景；
   - private_mode=False：保留 WKWebView 持久存储，主题 / 字号 / 已读记录
     等 localStorage 数据跨启动保留；
3. 窗口关闭（或 Ctrl+C / SIGINT）时优雅停止 uvicorn（先排空存量请求再退出），
   确保无孤儿进程残留——后端与窗口同进程，随主进程一并回收。

运行：python desktop.py（纯浏览器模式仍可用 python main.py）
打包：scripts/package_mac.sh → dist/EnglishReader.app
      scripts/package_win.bat → dist/EnglishReader.exe
"""

from __future__ import annotations

import socket
import sys
import threading
import time

import uvicorn
import webview

from config import DEBUG, PORT

# 桌面壳固定绑定回环地址：纯本地单机应用，不向局域网暴露端口
HOST = "127.0.0.1"

WINDOW_TITLE = "EnglishReader · 本地英文精读"
WINDOW_WIDTH = 1280
WINDOW_HEIGHT = 860
WINDOW_MIN_SIZE = (960, 600)
STARTUP_TIMEOUT = 15.0    # 等待后端端口就绪的上限（秒）
SHUTDOWN_JOIN = 5.0       # 优雅关闭时等待存量请求排空的上限（秒）

_server: uvicorn.Server | None = None
_server_thread: threading.Thread | None = None


def _port_open(host: str, port: int) -> bool:
    """探测 host:port 是否已有服务在监听。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


def _pick_port(host: str, preferred: int) -> int:
    """优先使用配置端口；被占用（如已另开 python main.py）时改用随机空闲端口。"""
    if not _port_open(host, preferred):
        return preferred
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return sock.getsockname()[1]


def _start_backend(host: str, port: int) -> tuple[uvicorn.Server, threading.Thread]:
    """后台线程启动 uvicorn（与 main.py 共用同一 FastAPI 实例与 ./data/ 数据）。"""
    from main import app  # 顶层导入：同时保证 PyInstaller 静态分析能收集全部依赖

    config = uvicorn.Config(app, host=host, port=port, log_level="info", access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="uvicorn-server", daemon=True)
    thread.start()
    return server, thread


def _wait_port(host: str, port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if _port_open(host, port):
            return True
        time.sleep(0.15)
    return False


def _stop_backend() -> None:
    """请求 uvicorn 优雅退出（should_exit 由其事件循环轮询，先排空存量请求）。"""
    if _server is not None:
        _server.should_exit = True


def _on_window_closed() -> None:
    """窗口关闭事件：立即通知后端退出（最终清理仍由 main() 的 finally 兜底）。"""
    _stop_backend()


def main() -> int:
    global _server, _server_thread

    port = _pick_port(HOST, PORT)
    _server, _server_thread = _start_backend(HOST, port)

    if not _wait_port(HOST, port, STARTUP_TIMEOUT):
        print(
            f"[desktop] 后端服务启动失败（{HOST}:{port}），"
            "请确认 ./data/ 目录可写、依赖完整后重试。",
            file=sys.stderr,
        )
        return 1

    url = f"http://{HOST}:{port}"
    print(f"[desktop] 后端已就绪：{url}（窗口关闭即自动停止服务）")

    window = webview.create_window(
        WINDOW_TITLE,
        url,
        width=WINDOW_WIDTH,
        height=WINDOW_HEIGHT,
        min_size=WINDOW_MIN_SIZE,
        text_select=True,     # 允许原生文本选择（pywebview 默认禁用，否则无法划词取词/复制）
        zoomable=True,        # 原生缩放（Cmd/Ctrl + 滚轮、手势）
        vibrancy=True,        # macOS Vibrancy 毛玻璃背景（其他平台自动忽略）
    )
    window.events.closed += _on_window_closed

    try:
        # private_mode=False：关闭隐私模式，localStorage（主题/字号/打卡去重）跨启动持久化
        webview.start(debug=DEBUG, private_mode=False)
    finally:
        # webview.start() 返回 = 所有窗口已关闭；优雅终止后端并等待排空
        _stop_backend()
        if _server_thread is not None:
            _server_thread.join(timeout=SHUTDOWN_JOIN)
        print("[desktop] 已退出，后端服务停止。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
