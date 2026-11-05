"""打包成单文件 exe。

    python tools/build_exe.py

产物落在项目根目录的「翔的爬虫.exe」，中间目录 build/ 与 dist/ 会清掉。
exe 启动时会在自己旁边铺开 adapters/、out/、.state/，所以拷给别人只给这一个文件就行。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NAME = "翔的爬虫"

ARGS = [
    "--noconfirm",
    "--clean",
    "--onefile",
    "--windowed",
    "--name",
    NAME,
    "--icon",
    os.path.join("assets", "app.ico"),
    "--add-data",
    "web;web",
    "--add-data",
    "adapters;adapters",
    "--add-data",
    "assets;assets",
    # uvicorn 的协议/事件循环是运行时才导入的，必须整包带上
    "--collect-submodules",
    "uvicorn",
    # CDP 取 DOM 用的 websockets 是函数内延迟导入，静态扫描扫不到
    "--collect-submodules",
    "websockets",
    # pywebview 与 pythonnet 在 Windows 上走 .NET + WebView2
    "--collect-all",
    "webview",
    "--collect-all",
    "pythonnet",
    "--collect-all",
    "clr_loader",
    "--exclude-module",
    "PyQt5",
    "--exclude-module",
    "PyQt6",
    "--exclude-module",
    "PySide2",
    "--exclude-module",
    "PySide6",
    "--exclude-module",
    "tkinter",
    "--exclude-module",
    "pandas",
    "--exclude-module",
    "numpy",
    "app.py",
]


def human(size: int) -> str:
    return f"{size / 1024 / 1024:.1f} MB"


def main() -> int:
    print("开始打包…")
    subprocess.run([sys.executable, "-m", "PyInstaller", *ARGS], cwd=BASE, check=True)

    built = os.path.join(BASE, "dist", f"{NAME}.exe")
    if not os.path.exists(built):
        print("打包失败：没有产出 exe")
        return 1

    target = os.path.join(BASE, f"{NAME}.exe")
    shutil.copy2(built, target)

    for junk in ("build", "dist"):
        shutil.rmtree(os.path.join(BASE, junk), ignore_errors=True)
    for junk in (f"{NAME}.spec",):
        path = os.path.join(BASE, junk)
        if os.path.exists(path):
            os.remove(path)

    print(f"\n完成  {target}")
    print(f"体积  {human(os.path.getsize(target))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
