"""在桌面创建「翔的爬虫」快捷方式。

    python tools/make_shortcut.py

优先指向打包好的 exe；没打包就退回 pythonw + app.py。
用 pylnk3 直接写 .lnk 二进制，不走 COM，所以在受限环境里也能跑。
"""

from __future__ import annotations

import os
import sys
import winreg

import pylnk3

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP = os.path.join(BASE, "app.py")
EXE = os.path.join(BASE, "翔的爬虫.exe")
ICON = os.path.join(BASE, "assets", "app.ico")
LNK_NAME = "翔的爬虫.lnk"


def desktop_dir() -> str:
    """读注册表拿真实桌面路径，兼容 OneDrive / 自定义重定向。"""
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Explorer\Shell Folders",
        )
        with key:
            path, _ = winreg.QueryValueEx(key, "Desktop")
        if path and os.path.isdir(path):
            return path
    except OSError:
        pass
    return os.path.join(os.environ.get("USERPROFILE", ""), "Desktop")


def launcher_python() -> str:
    """优先 pythonw.exe，双击时不弹黑框。"""
    folder = os.path.dirname(sys.executable)
    for name in ("pythonw.exe", "python.exe"):
        candidate = os.path.join(folder, name)
        if os.path.exists(candidate):
            return candidate
    return sys.executable


def main() -> int:
    if os.path.exists(EXE):
        target, arguments, icon = EXE, "", EXE
        mode = "exe"
    else:
        if not os.path.exists(APP):
            print(f"既没有 {EXE}，也没有 {APP}")
            return 1
        target, arguments = launcher_python(), f'"{APP}"'
        icon = ICON if os.path.exists(ICON) else None
        mode = "python"

    desktop = desktop_dir()
    lnk_path = os.path.join(desktop, LNK_NAME)

    print(f"模式   {mode}")
    print(f"目标   {target}")
    if arguments:
        print(f"参数   {arguments}")
    print(f"位置   {lnk_path}")

    pylnk3.for_file(
        target,
        lnk_path,
        arguments=arguments or None,
        description="翔的爬虫",
        icon_file=icon,
        work_dir=BASE,
        window_mode=pylnk3.WINDOW_NORMAL,
    )

    parsed = pylnk3.parse(lnk_path)
    print("\n回读校验")
    print(f"  arguments  {parsed.arguments}")
    print(f"  work_dir   {parsed.work_dir}")
    print(f"  icon       {parsed.icon}")
    print(f"  size       {os.path.getsize(lnk_path)} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
