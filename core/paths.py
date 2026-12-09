"""统一的路径解析。

打包成 exe 之后有两类目录，必须分开：

    只读资源  sys._MEIPASS        web/、assets/、内置 adapters/
    可写数据  exe 旁边               out/、.state/、用户自己加的 adapters/

混在一起的后果很典型：单文件 exe 每次启动都解压到新的临时目录，
昨天抓的数据今天就找不到了。
"""

from __future__ import annotations

import os
import shutil
import sys

FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    RESOURCE_DIR = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))
    APP_DIR = os.path.dirname(os.path.abspath(sys.executable))
else:
    APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    RESOURCE_DIR = APP_DIR

# 界面允许就地覆盖：exe 旁边的 web/ 优先于打包进去的那份。
# 改文案、调样式这种事不该逼着人重新打包一遍 23 MB 的 exe；
# 没有这个目录（比如只拷了 exe 给别人）就仍然用内置的。
_LOCAL_WEB = os.path.join(APP_DIR, "web")
WEB_DIR = (
    _LOCAL_WEB
    if os.path.isfile(os.path.join(_LOCAL_WEB, "index.html"))
    else os.path.join(RESOURCE_DIR, "web")
)
ICON_FILE = os.path.join(RESOURCE_DIR, "assets", "app.ico")
BUNDLED_ADAPTERS = os.path.join(RESOURCE_DIR, "adapters")

ADAPTER_DIR = os.path.join(APP_DIR, "adapters")
OUT_DIR = os.path.join(APP_DIR, "out")
STATE_DIR = os.path.join(APP_DIR, ".state")
LOG_FILE = os.path.join(STATE_DIR, "app.log")


def ensure_user_files() -> None:
    """首次运行时在程序旁边铺开可写目录。

    适配器要能被用户改，所以从只读资源里复制一份出来，已存在就不动。
    """
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(STATE_DIR, exist_ok=True)

    if os.path.isdir(ADAPTER_DIR):
        return
    os.makedirs(ADAPTER_DIR, exist_ok=True)
    if os.path.isdir(BUNDLED_ADAPTERS):
        for name in os.listdir(BUNDLED_ADAPTERS):
            if not name.endswith(".yaml"):
                continue
            shutil.copy2(os.path.join(BUNDLED_ADAPTERS, name), os.path.join(ADAPTER_DIR, name))
