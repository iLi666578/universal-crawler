"""登录态管理。

思路很朴素，但它是「要登录才能看」这类站点唯一靠谱的做法：

    用爬虫自己的浏览器配置目录打开一个**可见**窗口
    → 用户在这个窗口里正常登录
    → Cookie 落在该目录里
    → 之后无头渲染用同一个目录，自然带着登录态

不碰用户日常浏览器的 Cookie，也不需要用户手动粘贴 Cookie 字符串。

每个站点一个独立目录（按域名），互不干扰，也方便单独清理。
"""

from __future__ import annotations

import os
import re
import subprocess
import time
from urllib.parse import urlparse

from .paths import APP_DIR, STATE_DIR

PROFILE_ROOT = os.path.join(APP_DIR, ".browser")

# 登录窗口的进程句柄：窗口关掉（进程退出）就是"用户操作完了"的信号。
# 只放在内存里——进程重启后窗口本来也不在了。
_LOGIN_WINDOWS: dict[str, subprocess.Popen] = {}

# 每个站点的会话健康状况：什么时候被要求登录过、什么时候登录过、上次成功是什么时候。
# 用来在界面上标"需要重新登录"，而不是让用户自己记。
HEALTH_FILE = os.path.join(STATE_DIR, "sessions.json")

BROWSER_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]


def find_browser() -> str | None:
    for path in BROWSER_CANDIDATES:
        if os.path.exists(path):
            return path
    return None


def browser_version(browser: str) -> str | None:
    """从安装目录里的版本号文件夹读出主版本，用于拼一个真实的 UA。"""
    folder = os.path.dirname(browser)
    try:
        names = [d for d in os.listdir(folder) if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", d)]
    except OSError:
        return None
    if not names:
        return None
    return max(names, key=lambda v: [int(x) for x in v.split(".")])


def user_agent() -> str:
    """真实浏览器的 UA。

    `--headless` 会让 UA 里带上 "HeadlessChrome"，正常用户不会发这个字符串，
    等于主动告诉对方我是脚本。这里换成同版本正常浏览器的写法。

    注意：只改这一层。伪造 Canvas/WebGL 指纹、绕过验证码那类不做——
    那是突破访问控制，不是"当个正常客户端"。
    """
    template = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/{}.0.0.0 Safari/537.36"
    )
    browser = find_browser()
    version = browser_version(browser) if browser else None
    major = version.split(".")[0] if version else "142"
    ua = template.format(major)
    if browser and "edge" in browser.lower():
        ua += f" Edg/{major}.0.0.0"
    return ua


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^\w.-]", "_", name or "")
    return cleaned[:48] or "default"


def profile_dir(name: str) -> str:
    path = os.path.join(PROFILE_ROOT, _safe_name(name))
    os.makedirs(path, exist_ok=True)
    return path


COOKIE_PATHS = (
    os.path.join("Default", "Network", "Cookies"),  # 新版 Chromium
    os.path.join("Default", "Cookies"),             # 旧版
)


def has_login(name: str) -> bool:
    """配置目录里有没有 Cookie 文件，有就当作这个站点已经建立过会话。"""
    root = os.path.join(PROFILE_ROOT, _safe_name(name))
    for relative in COOKIE_PATHS:
        path = os.path.join(root, relative)
        if os.path.exists(path) and os.path.getsize(path) > 0:
            return True
    return False


def profile_for_url(url: str) -> str | None:
    """这个网址对应的站点登录过吗？登录过就返回它的配置目录。"""
    host = urlparse(url).netloc
    if not host:
        return None
    if has_login(host):
        return os.path.join(PROFILE_ROOT, _safe_name(host))
    return None


def open_login(url: str) -> dict:
    """开一个可见浏览器窗口，让用户登录。函数立即返回，不阻塞。"""
    browser = find_browser()
    if not browser:
        return {"ok": False, "message": "没找到 Edge 或 Chrome，无法打开登录窗口"}

    host = urlparse(url).netloc or "default"
    path = profile_dir(host)
    command = [
        browser,
        f"--user-data-dir={path}",
        "--no-first-run",
        "--no-default-browser-check",
        "--new-window",
        url,
    ]
    try:
        proc = subprocess.Popen(command)
    except OSError as exc:
        return {"ok": False, "message": f"打开浏览器失败：{exc}"}

    _LOGIN_WINDOWS[host] = proc
    return {
        "ok": True,
        "host": host,
        "pid": proc.pid,
        "message": f"已打开浏览器窗口，登录 {host} 后关闭这个窗口，程序会自动继续",
    }


def login_window(url: str) -> dict:
    """登录窗口还开着吗？关掉之后 Cookie 有没有落下来？

    界面据此判断"用户操作完了"，然后自动把刚才失败的任务重跑一遍——
    不需要用户登录完再回去点一次"重试"。
    """
    host = urlparse(url).netloc or "default"
    proc = _LOGIN_WINDOWS.get(host)
    pid = proc.pid if proc is not None else None
    running = bool(proc is not None and proc.poll() is None)
    if proc is not None and not running:
        _LOGIN_WINDOWS.pop(host, None)
    return {"host": host, "running": running, "pid": pid, "has_cookie": has_login(host)}


def _load_health() -> dict:
    import json

    try:
        with open(HEALTH_FILE, encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_health(data: dict) -> None:
    import json

    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(HEALTH_FILE, "w", encoding="utf-8") as fh:
            json.dump(data, fh, ensure_ascii=False, indent=1)
    except OSError:
        pass


def record_health(url: str, ok: bool | None = None, need_login: bool | None = None) -> None:
    """记一笔：这次成功了吗？这次是不是被要求登录了？"""
    host = urlparse(url).netloc or ""
    if not host:
        return
    data = _load_health()
    entry = data.get(host) or {}
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if need_login:
        entry["need_login_at"] = stamp
    if ok:
        entry["last_ok_at"] = stamp
        entry.pop("need_login_at", None)
    data[host] = entry
    _save_health(data)


def health() -> dict:
    """每个站点的会话状态，"需要重登"的会被界面标出来。"""
    data = _load_health()
    for host in list(_LOGIN_WINDOWS):
        data.setdefault(host, {})["window_open"] = _LOGIN_WINDOWS[host].poll() is None
    return data


def sessions() -> list[dict]:
    if not os.path.isdir(PROFILE_ROOT):
        return []
    found = []
    for name in sorted(os.listdir(PROFILE_ROOT)):
        folder = os.path.join(PROFILE_ROOT, name)
        if not os.path.isdir(folder) or ".removed-" in name:
            continue
        found.append({"host": name, "logged_in": has_login(name)})
    status = _load_health()
    for item in found:
        extra = status.get(item["host"]) or {}
        item.update({
            "need_login": bool(extra.get("need_login_at")),
            "need_login_at": extra.get("need_login_at"),
            "last_ok_at": extra.get("last_ok_at"),
        })
    return found


def _dir_size(path: str) -> int:
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _wipe(path: str) -> bool:
    import shutil

    try:
        shutil.rmtree(path, ignore_errors=True)
    except BaseException:
        # 安全策略可能直接 SystemExit，别让清理把进程带走
        pass
    return not os.path.exists(path)


TEMP_PREFIXES = ("crawl-profile-", "crawl-visible-", "crawl-browser-profile")


def cleanup_temp_profiles(keep_current: bool = True) -> dict:
    """清掉历史遗留的浏览器临时配置目录。

    每个进程用自己的 `crawl-profile-<pid>`，进程退出后目录会留在临时目录里，
    一个几十上百 MB。不清理的话，用得越久占得越多——这是真正的空间黑洞，
    抓取产生的 CSV 才几十 KB。
    """
    import tempfile

    root = tempfile.gettempdir()
    mine = set()
    if keep_current:
        mine = {f"{prefix}{os.getpid()}" for prefix in ("crawl-profile-", "crawl-visible-")}

    removed = 0
    freed = 0
    for name in os.listdir(root):
        # 目录名现在带线程号（crawl-profile-<pid>-<tid>），按前缀判断是本进程的
        if not name.startswith(TEMP_PREFIXES) or any(name.startswith(m) for m in mine):
            continue
        path = os.path.join(root, name)
        if not os.path.isdir(path):
            continue
        size = _dir_size(path)
        if _wipe(path):
            removed += 1
            freed += size
    return {"removed": removed, "freed": freed}


def storage_report() -> dict:
    import tempfile

    from .paths import APP_DIR, STATE_DIR

    out_dir = os.path.join(APP_DIR, "out")
    state_dir = os.path.join(APP_DIR, ".state")

    temp_total = 0
    temp_count = 0
    root = tempfile.gettempdir()
    for name in os.listdir(root):
        if name.startswith(TEMP_PREFIXES):
            path = os.path.join(root, name)
            if os.path.isdir(path):
                temp_total += _dir_size(path)
                temp_count += 1

    # 图片在 out/images 下，本来就含在 out 里。单独报一份是为了让用户
    # 看清"空间到底被什么吃了"——几百 KB 的 CSV 和几百 MB 的图片
    # 混在一个数字里，清理时根本不知道该删哪个。
    try:
        from .images import total_bytes as _images_bytes

        images_size = _images_bytes()
    except Exception:
        images_size = 0

    report = {
        "out": _dir_size(out_dir) if os.path.isdir(out_dir) else 0,
        "images": images_size,
        "state": _dir_size(state_dir) if os.path.isdir(state_dir) else 0,
        "browser": _dir_size(PROFILE_ROOT) if os.path.isdir(PROFILE_ROOT) else 0,
        "temp": temp_total,
        "temp_dirs": temp_count,
    }
    report["total"] = report["out"] + report["state"] + report["browser"] + report["temp"]
    return report


def clear_session(name: str) -> dict:
    """退出登录。

    浏览器配置目录动辄上千个文件，直接递归删除既慢又容易被各种保护机制拦。
    先原子改名（瞬间生效，程序立刻当它不存在），再尽力清理，清不掉就算了。
    """
    import shutil
    import time

    folder = os.path.join(PROFILE_ROOT, _safe_name(name))
    if not os.path.isdir(folder):
        return {"ok": False, "message": "这个站点没有登录记录"}

    trash = f"{folder}.removed-{int(time.time())}"
    try:
        os.rename(folder, trash)
    except OSError as exc:
        return {"ok": False, "message": f"清理失败：{exc}"}

    try:
        shutil.rmtree(trash, ignore_errors=True)
    except BaseException:
        # 某些安全策略会直接 SystemExit，这里吞掉，别让接口挂掉
        pass

    return {"ok": True, "message": "已退出登录"}
