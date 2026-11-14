"""桌面壳：把采集台包成一个独立窗口的应用。

    pythonw app.py        # 双击桌面图标走的就是这条

做的事很少：起一个本地服务，开一个 WebView2 窗口指向它，窗口关掉进程就退。
真正的界面还是 web/index.html，改了不用重启打包。
"""

from __future__ import annotations

import ctypes
import json
import os
import socket
import sys
import threading
import time
import traceback
import urllib.request

from core.paths import ICON_FILE, LOG_FILE, ensure_user_files
from core.session import cleanup_temp_profiles

ICON = ICON_FILE
LOG = LOG_FILE

APP_NAME = "翔的爬虫"
APP_ID = "xiang.crawler.app"  # 让任务栏把它当成独立应用，而不是 python


def _log(message: str) -> None:
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        with open(LOG, "a", encoding="utf-8") as fh:
            fh.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}\n")
    except Exception:
        pass


def _port_open(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _healthy(port: int, timeout: float = 0.8) -> bool:
    return _service_version(port, timeout) is not None


def _service_version(port: int, timeout: float = 0.8) -> str | None:
    """问一下这个端口上跑的是哪个版本；不是本程序就返回 None。"""
    try:
        url = f"http://127.0.0.1:{port}/api/health"
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            return json.loads(resp.read().decode("utf-8")).get("version")
    except Exception:
        return None


def _own_version() -> str | None:
    try:
        from api import app

        return app.version
    except Exception:
        return None


def pick_port(preferred: int = 8000) -> tuple[int, bool]:
    """返回 (端口, 是否复用了已在跑的服务)。

    顺序很重要：先探端口再探健康。反过来的话，对一个只监听不响应的端口
    发 HTTP 请求会把 backlog 占住，后续探测就误判成「端口空闲」。

    只在**版本一致**时才复用：旧进程没关干净时，8000 上照样有人应答，
    新窗口连上去看着是新的，后端跑的却是几天前的代码——这次"改了没生效"
    就是它。版本对不上就换一个端口，自己起一份。
    """
    if not _port_open(preferred):
        return preferred, False

    running = _service_version(preferred)
    mine = _own_version()
    if running is not None and (mine is None or running == mine):
        return preferred, True

    if running is not None:
        _log(f"端口 {preferred} 上是旧版本 {running}（当前 {mine}），换端口启动")
    for candidate in range(8010, 8080):
        if not _port_open(candidate):
            return candidate, False
    raise RuntimeError("8000-8080 没有可用端口")


def serve(port: int) -> None:
    import uvicorn

    from api import app

    uvicorn.run(app, host="127.0.0.1", port=port, log_level="error")


def wait_ready(port: int, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _healthy(port):
            return True
        time.sleep(0.15)
    return False


def _apply_icon(window) -> None:
    """把窗口图标换成自己的，失败就算了，不影响用。"""
    if os.path.exists(ICON):
        try:
            import clr

            clr.AddReference("System.Windows.Forms")
            from System.Drawing import Icon

            native = getattr(window, "native", None)
            if native is not None and hasattr(native, "Icon"):
                native.Icon = Icon(ICON)
        except Exception as exc:
            _log(f"设置窗口图标失败：{exc}")

    # 自检用：设了 CRAWL_AUTOCLOSE 就显示几秒后自动关窗
    seconds = os.environ.get("CRAWL_AUTOCLOSE")
    if seconds:
        time.sleep(float(seconds))
        _log(f"自检：{seconds}s 后自动关闭窗口")
        try:
            window.destroy()
        except Exception:
            pass


def _ensure_streams() -> None:
    """pythonw 下 sys.stdout/stderr 是 None，uvicorn 打日志会直接崩。

    所以一进来就把它们接到日志文件上，出问题也有据可查。
    """
    if sys.stdout is not None and sys.stderr is not None:
        return
    try:
        os.makedirs(os.path.dirname(LOG), exist_ok=True)
        stream = open(LOG, "a", encoding="utf-8", buffering=1)
    except Exception:
        stream = open(os.devnull, "w", encoding="utf-8")
    if sys.stdout is None:
        sys.stdout = stream
    if sys.stderr is None:
        sys.stderr = stream


def main() -> int:
    ensure_user_files()

    # 上次运行遗留的浏览器临时配置一个几十上百 MB，启动时先清掉
    try:
        cleanup_temp_profiles()
    except Exception:
        pass

    # 必须在建窗口之前设，任务栏才会用我们自己的图标和分组
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    except Exception:
        pass

    try:
        port, reused = pick_port()
    except RuntimeError as exc:
        _log(f"端口选择失败：{exc}")
        return 1

    if not reused:
        threading.Thread(target=serve, args=(port,), daemon=True).start()
        if not wait_ready(port):
            _log("后端启动超时")
            return 1

    url = f"http://127.0.0.1:{port}/"
    _log(f"启动 {APP_NAME} -> {url}（复用：{reused}）")

    try:
        import webview
    except ImportError:
        _log("没有 pywebview，退化为系统浏览器")
        import webbrowser

        webbrowser.open(url)
        # 浏览器模式下自身要活着，否则服务跟着线程一起没了
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            return 0
        return 0

    window = webview.create_window(
        APP_NAME,
        url,
        width=1320,
        height=860,
        min_size=(1000, 640),
        background_color="#F6F6F3",
    )
    webview.start(_apply_icon, window)
    _log("窗口已关闭，退出")
    return 0


if __name__ == "__main__":
    _ensure_streams()
    try:
        raise SystemExit(main())
    except SystemExit:
        raise
    except Exception:
        _log("未捕获异常：\n" + traceback.format_exc())
        raise
