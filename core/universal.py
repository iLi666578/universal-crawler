"""通用抓取：给一个网址，自动识别列表并抽出结构化数据。

流程：

    静态抓取 → 自动识别 → 识别不出来 → 用 Edge 无头渲染再试 → 仍不行就给诊断

Edge 无头这一段是白捡的：Windows 自带 Edge，`--dump-dom` 能把 SPA 渲染完再
吐 HTML，既不用装 Playwright，也不用往 exe 里塞 Chromium。
"""

from __future__ import annotations

import os
import subprocess
import tempfile

from bs4 import BeautifulSoup

from .adapter import Adapter
from . import cdp
from .blocked import diagnose as blocked_diagnose
from .blocked import summarize as blocked_summarize
from .discover import discover, next_page_url
from .fetch import Fetcher, decode
from .keyword import split_paragraphs
from .session import find_browser, profile_dir, profile_for_url, user_agent

RENDER_MIN_TEXT = 200


def _kill_tree(pid: int) -> None:
    """Edge 会拉起一堆子进程，只杀父进程会留下僵尸和没关闭的句柄。"""
    try:
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(pid)],
            capture_output=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except Exception:
        pass


def _profile_path(profile: str | None, visible: bool) -> str:
    """登录过的站点用专属配置目录，否则按进程复用。"""
    if profile:
        return profile_dir(profile)
    suffix = "visible" if visible else "profile"
    path = os.path.join(tempfile.gettempdir(), f"crawl-{suffix}-{os.getpid()}")
    os.makedirs(path, exist_ok=True)
    return path


def render_html(
    url: str,
    wait_ms: int = 4000,
    timeout: float = 20.0,
    profile: str | None = None,
    visible: bool = False,
) -> str | None:
    """用浏览器打开页面，等 JS 跑完再把 DOM 吐出来。

    visible=True 时开一个**真的有窗口**的浏览器（走 CDP 取 DOM）。
    它本来就是真浏览器，不需要任何伪装——面对专门拦无头的站点，这是最直接的办法。

    无头模式踩过的两个坑：

    1. 不指定 --user-data-dir 的话，系统里已经开着 Edge 时，新命令会被
       交给现有实例处理，然后立刻退出，stdout 里什么都没有。
    2. stdout 用管道会有死锁风险——Edge 的子进程继承了写端句柄，
       父进程被 kill 之后读端仍然等不到 EOF。所以这里直接重定向到文件。
    """
    browser = find_browser()
    if not browser:
        return None

    # profile 传了就说明这个站点登录过，必须用它的配置目录才能带上 Cookie。
    # 没传就按进程复用：全新目录会触发 Edge 首次初始化，白白多等十秒；
    # 全局共用一个又会被别的进程锁住，所以折中成「每个进程一个」。
    profile_path = _profile_path(profile, visible)

    if visible:
        return cdp.grab(url, profile_path, headed=True, timeout=max(timeout, 30))

    handle, out_path = tempfile.mkstemp(prefix="crawl-dom-", suffix=".html")
    os.close(handle)

    command = [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-sandbox",
        "--hide-scrollbars",
        "--disable-extensions",
        "--mute-audio",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-background-networking",
        f"--user-data-dir={profile_path}",
        "--disable-sync",
        "--disable-default-apps",
        "--disable-features=Translate,MediaRouter",
        f"--user-agent={user_agent()}",
        "--lang=zh-CN",
        "--window-size=1440,900",
        f"--virtual-time-budget={wait_ms}",
        "--dump-dom",
        url,
    ]

    kwargs = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW

    try:
        with open(out_path, "wb") as sink:
            proc = subprocess.Popen(command, stdout=sink, stderr=subprocess.DEVNULL, **kwargs)
            try:
                proc.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _kill_tree(proc.pid)

        with open(out_path, encoding="utf-8", errors="replace") as fh:
            html = fh.read()
    except OSError:
        return None
    finally:
        try:
            os.remove(out_path)
        except OSError:
            pass

    if "<html" not in html.lower() and "<body" not in html.lower():
        return None
    return html


def _text_len(html: str) -> int:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    if soup.body is None:
        return 0
    return len(soup.body.get_text(" ", strip=True))


def load_page(
    url: str,
    fetcher: Fetcher,
    render: str = "auto",
    profile: str | None = None,
    visible: bool = False,
) -> tuple[str | None, str]:
    """返回 (html, 使用的方式)。"""
    html = None
    if render != "always" and not visible:
        try:
            resp = fetcher.get(url)
            html = decode(resp)
        except Exception:
            html = None

    if not visible and html is not None and render != "always" and _text_len(html) >= RENDER_MIN_TEXT:
        return html, "http"

    if render == "never" and not visible:
        return html, "http"

    rendered = render_html(url, profile=profile, visible=visible)
    if rendered and _text_len(rendered) > (_text_len(html) if html else 0):
        return rendered, "browser"
    return html, "http" if html else "failed"


def _diagnose(html: str | None, url: str) -> dict:
    """返回 {reason, blocked}。

    这里刻意把"被拦"和"没找到列表"分开：前者用户能采取行动（换真实窗口、
    去登录、等一会儿），后者只能说明这个页面不适合列表化。混成一句话
    会让人对着一个没有解法的问题反复重试。
    """
    if html is None:
        return {
            "reason": "页面抓不下来。可能是网络不通、需要登录，或者站点拦了非常规 User-Agent。",
            "blocked": None,
        }

    info = blocked_diagnose(200, html, "html")
    if info:
        return {"reason": blocked_summarize(info), "blocked": info}

    return {
        "reason": "页面上没有找到重复的列表结构。也许是详情页、单篇文章，或者列表由特殊方式加载。",
        "blocked": None,
    }


def crawl(
    url: str,
    max_pages: int = 1,
    render: str = "auto",
    fetcher: Fetcher | None = None,
    on_progress=None,
    visible: bool = False,
) -> dict:
    """给一个网址，返回识别结果和前几页数据。"""

    def emit(stage: str, **extra) -> None:
        if on_progress is None:
            return
        try:
            on_progress({"stage": stage, **extra})
        except Exception:
            pass

    fetcher = fetcher or Fetcher(delay=0.5, retries=2, timeout=12)

    emit("fetching", url=url)
    # 这个站点登录过就用它的配置目录，否则用匿名配置
    profile = profile_for_url(url)
    html, method = load_page(url, fetcher, render, profile=profile, visible=visible)
    if not html:
        detail = _diagnose(html, url)
        return {
            "ok": False,
            "reason": detail["reason"],
            "blocked": detail["blocked"],
            "method": method,
            "logged_in": bool(profile),
        }
    if method == "browser":
        emit("rendered", url=url)

    emit("analyzing")
    result = discover(html, url)

    # 静态抓取没识别出来，换个渲染版本再试一次
    if not result.get("ok") and method == "http" and render != "never":
        emit("rendering", url=url)
        rendered = render_html(url, profile=profile, visible=visible)
        if rendered:
            retry = discover(rendered, url)
            if retry.get("ok"):
                html, method, result = rendered, "browser", retry
            else:
                # 渲染之后还认不出来。如果渲染结果本身就是风控页，
                # "被拦"比"没找到列表"有用得多，别把它盖掉
                detail = _diagnose(rendered, url)
                result = {
                    "ok": False,
                    "reason": detail["reason"]
                    if detail["blocked"]
                    else "用浏览器把页面渲染出来之后，仍然没有找到像列表的结构",
                    "blocked": detail["blocked"],
                }
        else:
            result = {
                "ok": False,
                "reason": "这个页面要靠 JS 渲染，但浏览器没能取到内容——可能需要登录，或者站点限制了自动化访问",
                "blocked": None,
            }
        method = "browser"

    if not result.get("ok"):
        detail = _diagnose(html, url)
        return {
            "ok": False,
            "reason": result.get("reason") or detail["reason"],
            "blocked": result.get("blocked") or detail["blocked"],
            "method": method,
        }

    config = result["config"]
    adapter = Adapter(config)
    columns = list(adapter.fields.keys())

    rows: list[dict] = []
    seen: set = set()
    current_url = url
    current_html = html
    pages_done = 0

    def absorb(snapshot: str, tag: str) -> int:
        """把一份 HTML 里的条目并进 rows，返回新增条数。"""
        try:
            nodes = BeautifulSoup(snapshot, "lxml").select(adapter.items_expr)
        except Exception:
            nodes = []
        added = 0
        for node in nodes:
            row = adapter.map_item(node)
            # 关键词定位要用的段落文本，只留在内存里：不下发 columns、不进 CSV
            row["_paragraphs"] = split_paragraphs(node)
            key = row.get(adapter.key_field) if adapter.key_field else None
            if key in (None, ""):
                key = f"{tag}-{len(rows)}"
            if key in seen:
                continue
            seen.add(key)
            rows.append(row)
            added += 1
        return added

    stopped_reason = None

    for index in range(max(1, max_pages)):
        adapter.base_url = current_url
        before = len(rows)
        absorb(current_html, str(index))

        pages_done += 1
        emit("extracted", rows=len(rows), pages=pages_done, url=current_url)

        if index + 1 >= max_pages:
            break

        following = next_page_url(current_html, current_url)
        if not following:
            # 没有「下一页」链接，多半是按钮翻页或滚动加载。
            # 让浏览器真的去点 / 滚，比猜 URL 靠谱。
            remaining = max_pages - pages_done
            if remaining > 0:
                emit("rendering", url=url)
                snapshots = cdp.grab_paged(
                    url,
                    _profile_path(profile, visible),
                    pages=max_pages,
                    headed=visible,
                    item_selector=result["items_selector"],
                )
                grown = 0
                for snapshot in snapshots[1:]:
                    adapter.base_url = url
                    if absorb(snapshot, "adv"):
                        grown += 1
                        pages_done += 1
                        emit("extracted", rows=len(rows), pages=pages_done, url="（自动点击/滚动）")
                if not grown:
                    stopped_reason = "no_next"
            else:
                stopped_reason = "no_next"
            break

        next_html, _ = load_page(following, fetcher, render, profile=profile, visible=visible)
        if not next_html:
            stopped_reason = "fetch_failed"
            break
        if next_html == current_html:
            stopped_reason = "same_content"
            break

        current_html, current_url = next_html, following
        if len(rows) == before and index > 0:
            # 翻页还在继续，但一条新的都没抽到，多半每页内容一样
            stopped_reason = "same_content"

    return {
        "ok": True,
        "method": method,
        "logged_in": bool(profile),
        "score": result["score"],
        "count": result["count"],
        "requested_pages": max(1, max_pages),
        "pages": pages_done,
        "stopped_reason": stopped_reason,
        "items_selector": result["items_selector"],
        "columns": columns,
        "fields": result["fields"],
        "rows": rows,
        "config": config,
    }
