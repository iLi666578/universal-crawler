"""通用抓取：给一个网址，自动识别列表并抽出结构化数据。

流程：

    静态抓取 → 自动识别 → 识别不出来 → 用 Edge 无头渲染再试 → 仍不行就给诊断

Edge 无头这一段是白捡的：Windows 自带 Edge，`--dump-dom` 能把 SPA 渲染完再
吐 HTML，既不用装 Playwright，也不用往 exe 里塞 Chromium。
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import threading

from bs4 import BeautifulSoup

from .adapter import Adapter
from . import cdp
from .blocked import diagnose as blocked_diagnose
from .blocked import from_url as blocked_from_url
from .blocked import summarize as blocked_summarize
from .discover import discover, next_page_url
from .fetch import Budget, BudgetExceeded, Fetcher, decode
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
    """登录过的站点用专属配置目录，否则按进程复用。

    注意：`profile` 是 `profile_for_url()` 已经拼好的**完整目录**。
    早先这里直接丢给 `profile_dir()`，而它把入参当"站点名"再 sanitize 一次，
    结果在 `.browser/` 下多出一个 `D__pachong_.browser_www.zhihu.com` 这种怪目录——
    登录窗口用的是 `www.zhihu.com`，渲染用的却是那个空目录，于是"登录了还是抓不到"。
    """
    if profile:
        if os.path.isabs(profile):
            os.makedirs(profile, exist_ok=True)
            return profile
        return profile_dir(profile)
    suffix = "visible" if visible else "profile"
    # 带上线程号：同一进程里并发跑几个任务时，浏览器配置目录不能共用
    # （Chrome/Edge 的 user-data-dir 是独占锁，第二个任务会起不来）
    path = os.path.join(tempfile.gettempdir(), f"crawl-{suffix}-{os.getpid()}-{threading.get_ident()}")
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
        # 和 CDP 那条路共用名额：批量抓的时候同时开一堆浏览器，内存和风控都受不了
        with cdp.browser_slot():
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


SHELL_TEXT_LIMIT = 800
DATA_SCRIPT_HINTS = ("data", "bookmark", "list", "seed", "items", "nav", "content")
MAX_DATA_SCRIPT = 8 * 1024 * 1024


MOUNT_HINTS = re.compile(r"(?:^|[-_])(app|root|mount|container|main)(?:$|[-_])", re.I)


def _looks_like_shell(html: str) -> bool:
    """首页是不是只有一个空壳（正文由 JS 填）。

    两条判据，任一成立即可，但都要求可见文本少——只看文本短会把真正的小页面
    误判成空壳：

    1. 正文里写着「加载中 / loading」这种占位；
    2. 有个**空的挂载点**（`#app`、`#ice-container` 这类）且页面挂了 5 个以上脚本。
       淘宝那个活动页就是 `<div id="ice-container"></div>` + 30 个 script，
       正文 615 字全是 SEO 文案和导航。
    """
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    text = soup.body.get_text(" ", strip=True) if soup.body else ""
    if len(text) >= SHELL_TEXT_LIMIT:
        return False
    if "加载中" in text or "正在加载" in text or "loading" in html.lower():
        return True

    if html.lower().count("<script") < 5:
        return False

    # 正文少到只剩导航（政府网的政策列表只有 62 个字），又挂了一堆脚本：
    # 内容一定是脚本填的，别再当成"页面上没有列表"
    if len(text) < 200:
        return True
    for tag in soup.find_all(["div", "main", "section"]):
        if tag.get_text(strip=True):
            continue
        marker = " ".join([tag.get("id") or ""] + list(tag.get("class") or []))
        if MOUNT_HINTS.search(marker):
            return True
    return False


def _data_script_urls(html: str, base_url: str) -> list[str]:
    """同源、名字像数据文件的 <script src>。

    单页应用常把数据单独放成 `js/data.js`，首页只是个空壳。
    取这个文件比渲染页面既快又稳（渲染这类页面经常等不到 DOM）。
    """
    from urllib.parse import urljoin, urlparse

    base_host = urlparse(base_url).netloc
    found: list[str] = []
    for tag in BeautifulSoup(html, "lxml").find_all("script", src=True):
        url = urljoin(base_url, tag["src"].strip())
        if urlparse(url).netloc != base_host:
            continue
        name = urlparse(url).path.rsplit("/", 1)[-1].lower()
        if name.endswith(".json") or (name.endswith(".js")
                                      and any(hint in name for hint in DATA_SCRIPT_HINTS)):
            found.append(url)
    return found[:3]


def _from_data_scripts(html: str, url: str, fetcher: Fetcher) -> dict | None:
    from .discover import embedded_result
    from .embedded import pick_js

    title = ""
    soup = BeautifulSoup(html, "lxml")
    if soup.title and soup.title.get_text(strip=True):
        title = soup.title.get_text(strip=True)[:40]

    for script_url in _data_script_urls(html, url):
        try:
            resp = fetcher.get(script_url)
        except Exception:
            continue
        if len(resp.content) > MAX_DATA_SCRIPT:
            continue
        found = pick_js(decode(resp))
        if not found or found["count"] < 5:
            continue
        result = embedded_result(found, url, name=title)
        result["items_selector"] = "数据脚本 " + script_url.rsplit("/", 1)[-1] + " · " + (found["path"] or "")
        # 存成适配器时要抓的是这个 js 文件，不是页面本身
        result["config"]["source"] = {
            "type": "js",
            "url": script_url,
            "items": found["path"] or "",
            "base_url": url,
        }
        return result
    return None


def _from_platform_api(html: str, url: str, fetcher: Fetcher) -> dict | None:
    """空壳页的另一条路：正文在站点自己公开的接口里。

    论坛（Flarum）、部分 headless CMS 的页面 HTML 只有「正在加载…」，
    正文要等前端脚本起来后再去 `/api/...` 拉。静态资源一慢（论坛的
    forum.js 动辄 500KB），浏览器就一直卡在加载中，渲染也等不到。
    但接口本身对匿名开放——一个 GET 就拿到标题、作者、正文、时间。

    这条路只要 1~2 个请求（2~4 秒），比开浏览器快一个量级。
    """
    from urllib.parse import urlparse

    from .discover import embedded_result
    from .embedded import from_payload
    from .platforms import flarum_api_urls

    for api_url in flarum_api_urls(html, url):
        try:
            resp = fetcher.get(api_url)
        except Exception:
            continue
        found = from_payload(decode(resp))
        if not found or not found["count"]:
            continue

        soup = BeautifulSoup(html, "lxml")
        name = ""
        if soup.title and soup.title.get_text(strip=True):
            name = soup.title.get_text(strip=True).split(" - ")[0][:40]

        result = embedded_result(found, url, name=name)
        result["items_selector"] = "论坛接口 " + urlparse(api_url).path + " · " + found["path"]
        # 摊平后的行没法用现有 jsonpath 表达，先别给存成适配器，
        # 免得存下来的配置跑不通（前端按钮会自动禁用）
        result["single_page_only"] = True
        result["adapter_savable"] = False
        result["adapter_note"] = "论坛接口的数据暂不支持存成适配器（不是抓不到，是存下来跑不通）"
        return result
    return None


def _from_captured_apis(
    url: str,
    html: str,
    profile: str | None,
    visible: bool,
    budget: Budget | None = None,
) -> dict | None:
    """空壳页的最后一条路：让页面自己发请求，我们把 JSON 截下来。

    MSN 这类站 HTML 里一个字都没有，渲染也是白屏——正文是前端拿到接口数据后
    才画的。但那些接口对匿名开放，让页面自己发一次就能拿到原始数据，
    比解析一个永远不会出现的 DOM 靠得住。
    """
    from .discover import embedded_result
    from .embedded import from_payload

    if budget is not None:
        budget.acquire()   # 开浏览器本身也是一次页面请求

    profile_dir = _profile_path(profile, visible)
    payloads = cdp.grab_json_initial(url, profile_dir, headed=visible)

    if payloads is None:
        # 返回 None 是"浏览器没起来"，最常见的原因是配置目录还被上一个进程占着
        # （刚关掉窗口就重开）。换一个临时目录再试——匿名接口不需要登录态。
        payloads = cdp.grab_json_initial(url, tempfile.mkdtemp(prefix="cap-"), headed=visible)
    elif not payloads:
        # 起来了但一条 JSON 都没截到：可能是这一次请求没发出来，值得再来一次。
        # 截到了却解析不出来就不重试了，那是内容问题，不是运气问题。
        payloads = cdp.grab_json_initial(url, profile_dir, headed=visible)

    if not payloads:
        return None

    best: dict | None = None
    for body in payloads:
        found = from_payload(body)
        if not found or found["count"] < 3:
            continue
        if best is None or found["count"] > best["count"]:
            best = found
    if best is None:
        return None

    soup = BeautifulSoup(html, "lxml")
    name = ""
    if soup.title and soup.title.get_text(strip=True):
        name = soup.title.get_text(strip=True)[:40]

    result = embedded_result(best, url, name=name)
    result["items_selector"] = "页面接口 · " + (best["path"] or "JSON")
    result["single_page_only"] = True
    result["stop_reason"] = "api_snapshot"
    # 接口地址里常带会话参数（User / activityId），存成适配器下次就失效了
    result["adapter_savable"] = False
    result["adapter_note"] = "数据来自页面自己发的接口（地址带会话参数），存成适配器下次会失效"
    return result


def _worth_rendering(result: dict) -> bool:
    """DOM 结果小到不像正文时，值得再渲染一次看看。"""
    if not result.get("ok"):
        return True
    return (result.get("rows_total") or 0) < 6


def _better_result(new: dict, old: dict) -> bool:
    """渲染后的结果是不是明显更值得用。"""
    if not new.get("ok"):
        return False
    if not old.get("ok"):
        return True
    return (new.get("rows_total") or 0) > max(6, old.get("rows_total") or 0)


def load_page(
    url: str,
    fetcher: Fetcher,
    render: str = "auto",
    profile: str | None = None,
    visible: bool = False,
) -> tuple[str | None, str, str, str]:
    """返回 (html, 使用的方式, 直连失败原因, 重定向后的地址)。

    第三个值只在 HTTP 这一步失败时才有内容——"超时"和"连不上"要能分开说，
    否则用户对着"页面抓不下来"只能瞎猜。
    第四个值是最终的 URL：被风控跳转时，原地址看不出问题，落在哪个地址才是证据。
    """
    html = None
    error = ""
    final_url = ""
    if render != "always" and not visible:
        try:
            resp = fetcher.get(url)
            html = decode(resp)
            final_url = resp.url or ""
        except Exception as exc:
            html = None
            error = f"{type(exc).__name__}: {exc}"

    if not visible and html is not None and render != "always" and _text_len(html) >= RENDER_MIN_TEXT:
        return html, "http", error, final_url

    if render == "never" and not visible:
        return html, "http", error, final_url

    rendered = render_html(url, profile=profile, visible=visible)
    if rendered and _text_len(rendered) > (_text_len(html) if html else 0):
        return rendered, "browser", error, final_url
    return html, ("http" if html else "failed"), error, final_url


def _diagnose(html: str | None, url: str, error: str = "", final_url: str = "") -> dict:
    """返回 {reason, blocked}。

    这里刻意把"被拦"和"没找到列表"分开：前者用户能采取行动（换真实窗口、
    去登录、等一会儿），后者只能说明这个页面不适合列表化。混成一句话
    会让人对着一个没有解法的问题反复重试。
    """
    if html is None:
        lowered = error.lower()
        # 直连被拒时 html 是空的，但状态码还在错误串里（FetchError: HTTP 403）。
        # 403/401/429 是有明确含义的，别退回"页面抓不下来"这种模糊说法。
        status = re.search(r"http (\d{3})", lowered)
        if status:
            info = blocked_diagnose(int(status.group(1)), "", "html")
            if info:
                return {"reason": blocked_summarize(info), "blocked": info}
        if "timeout" in lowered or "timed out" in lowered:
            return {
                "reason": "站点响应超时——这次等够了时间也没返回内容。"
                          "这类站点第一次连接常常很慢，重试一次通常就过了；"
                          "一直超时说明对方在限速或限制这个网络。",
                "blocked": None,
            }
        if "connection" in lowered or "refused" in lowered or "resolve" in lowered:
            return {
                "reason": "连不上这个站点（域名解析失败或被拒绝连接）。"
                          "先确认网址能在浏览器里打开。",
                "blocked": None,
            }
        return {
            "reason": "页面抓不下来。可能是网络不通、需要登录，或者站点拦了非常规 User-Agent。"
                      + (f"（{error[:120]}）" if error else ""),
            "blocked": None,
        }

    # 地址特征优先：风控页/登录页的正文可能只有一行跳转脚本，靠文案抓不稳。
    # final_url 是重定向之后的地址——被风控跳转时，原地址是看不出问题的。
    info = blocked_from_url(final_url or url) or blocked_diagnose(200, html, "html")
    if info:
        return {"reason": blocked_summarize(info), "blocked": info}

    return {
        "reason": "页面上没有找到重复的列表结构。也许是详情页、单篇文章，或者列表由特殊方式加载。",
        "blocked": None,
    }


def _crawl_embedded(
    result: dict,
    url: str,
    max_pages: int,
    emit,
    profile: str | None,
    visible: bool,
    method: str,
    budget: Budget | None = None,
) -> dict:
    """页面把数据写在内嵌 JSON 里：首屏直接用它，后面的页去截接口。"""
    from .embedded import build_rows, columns_of, rows_from_payload

    embedded = result["embedded"]
    mapping = embedded["mapping"]
    columns = columns_of(mapping)
    key_field = "编号" if "编号" in mapping else ("链接" if "链接" in mapping else "标题")

    rows: list[dict] = []
    seen: set = set()
    for row in build_rows(embedded["records"], mapping, url):
        # 京东会把同一个 SKU 投放两次（广告位 + 自然位），标题价格完全一样。
        # 主键去重和 DOM 那条链路保持一致，别让同一件商品在表里出现两行。
        key = row.get(key_field) or row.get("标题")
        if key in seen:
            continue
        seen.add(key)
        row["_paragraphs"] = [str(v) for v in row.values() if v]
        rows.append(row)

    pages_done = 1
    stopped_reason = None

    emit("extracted", rows=len(rows), pages=pages_done, url=url)

    if max_pages > 1 and result.get("single_page_only"):
        # 详情页（一个帖子 + 它的回复）没有"下一页"，说清楚比空转好
        stopped_reason = result.get("stop_reason") or "single_page"
    elif max_pages > 1:
        # 首屏之外的数据由 XHR 给，DOM 里没有。让浏览器点「下一页」，
        # 把响应截下来，再用同一个识别器解析——比回头解析渲染后的卡片稳。
        if budget is not None:
            budget.acquire()   # 开浏览器本身也是一次页面请求，算进预算
        payloads = cdp.grab_json_pages(
            url,
            _profile_path(profile, visible),
            pages=max_pages,
            headed=visible,
            accept=lambda body: bool(rows_from_payload(body, url)),
            budget=budget,
        )
        if payloads is None:
            stopped_reason = "no_browser"
            payloads = []

        grown = 0
        for payload in payloads:
            added = 0
            for row in rows_from_payload(payload, url):
                key = row.get(key_field) or row.get("标题")
                if key in seen:
                    continue
                seen.add(key)
                row["_paragraphs"] = [str(v) for v in row.values() if v]
                rows.append(row)
                added += 1
            if added:
                grown += 1
                pages_done += 1
                emit("extracted", rows=len(rows), pages=pages_done, url="（接口翻页）")
        if not grown and stopped_reason is None:
            stopped_reason = "api_empty"

    return {
        "ok": True,
        "method": method,
        "source": "embedded",
        "logged_in": bool(profile),
        "score": result["score"],
        "count": len(rows),
        "requested_pages": max(1, max_pages),
        "pages": pages_done,
        "stopped_reason": stopped_reason,
        "items_selector": result["items_selector"],
        "columns": columns,
        "fields": result["fields"],
        "rows": rows,
        "config": result["config"],
        # 这两个标记是"这一份结果能不能存成适配器/能不能翻页"的依据，
        # 不带出去外层就只能当普通内嵌结果处理
        "single_page_only": bool(result.get("single_page_only")),
        "adapter_savable": result.get("adapter_savable", True),
        "adapter_note": result.get("adapter_note", ""),
    }


def crawl(
    url: str,
    max_pages: int = 1,
    render: str = "auto",
    fetcher: Fetcher | None = None,
    on_progress=None,
    visible: bool = False,
    budget_per_hour: int = 600,
    budget: Budget | None = None,
) -> dict:
    """给一个网址，返回识别结果和前几页数据。

    外面这层只做两件事：给 Fetcher 装一个请求预算，以及把"预算用尽"翻译成
    一句用户能照做的话（而不是抛异常）。抓取逻辑在 `_crawl` 里。
    """
    fetcher = fetcher or Fetcher(
        delay=0.5, retries=3, timeout=20, budget=Budget(per_hour=budget_per_hour)
    )
    try:
        result = _crawl(url, max_pages, render, fetcher, on_progress, visible, budget)
    except BudgetExceeded as exc:
        return {
            "ok": False,
            "reason": str(exc),
            "method": "http",
            "budget": fetcher.budget.snapshot(),
        }
    result["budget"] = fetcher.budget.snapshot()
    return result


def _crawl(
    url: str,
    max_pages: int = 1,
    render: str = "auto",
    fetcher: Fetcher | None = None,
    on_progress=None,
    visible: bool = False,
    budget: Budget | None = None,
) -> dict:
    """给一个网址，返回识别结果和前几页数据。"""

    def emit(stage: str, **extra) -> None:
        if on_progress is None:
            return
        try:
            on_progress({"stage": stage, **extra})
        except Exception:
            pass

    # 慢站很常见：12 秒会误杀（实测有站点首页要 15 秒才回），给到 20 秒、3 次
    fetcher = fetcher or Fetcher(
        delay=0.5, retries=3, timeout=20,
        # 批量任务会把同一个 Budget 传进来：并发跑的时候，限速要算总账
        budget=budget or Budget(per_hour=600),
    )

    emit("fetching", url=url)
    # 这个站点登录过就用它的配置目录，否则用匿名配置
    profile = profile_for_url(url)
    html, method, error, final_url = load_page(url, fetcher, render, profile=profile, visible=visible)
    if not html:
        detail = _diagnose(html, url, error, final_url)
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
    shell = _looks_like_shell(html)

    # 空壳页（正文只有「加载中…」）的 DOM 里往往只剩工具栏、菜单这类小结构，
    # 拿去当结果就是「抓到了但全是废话」。先找同源的数据脚本，一个请求拿全量。
    if shell and (not result.get("ok") or (result.get("rows_total") or 0) < 6):
        found = _from_data_scripts(html, url, fetcher)
        if found:
            emit("extracted", rows=found["count"], pages=0, url=url)
            result = found
        else:
            # 没有独立的 data.js 时，看看是不是论坛/CMS：正文在它公开的接口里
            platform = _from_platform_api(html, url, fetcher)
            if platform:
                emit("extracted", rows=platform["count"], pages=0, url=url)
                result = platform

    # DOM 一条都没认出来时，先让页面自己发接口——比渲染快，也更接近原始数据。
    # MSN 这类站 HTML 是空的、渲染也是白屏，只有接口里有正文。
    capture_tried = False
    if shell and not result.get("ok") and not result.get("single_page_only"):
        capture_tried = True
        captured = _from_captured_apis(url, html, profile, visible, fetcher.budget)
        if captured:
            emit("extracted", rows=captured["count"], pages=0, url="（页面接口）")
            result = captured
            method = "browser"

    # 空壳页即使"识别成功"也不可信——那几条多半是导航、工具栏、分类入口。
    # 渲染一次，和现有结果比，谁更像正文用谁（渲染很慢，只在空壳页上做）。
    if (shell and result.get("source") != "embedded" and method != "browser"
            and render != "never" and _worth_rendering(result)):
        emit("rendering", url=url)
        rendered = render_html(url, profile=profile, visible=visible)
        if rendered:
            retry = discover(rendered, url)
            if _better_result(retry, result):
                html, method, result = rendered, "browser", retry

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
                detail = _diagnose(rendered, url, final_url=final_url)
                result = {
                    "ok": False,
                    "reason": detail["reason"]
                    if detail["blocked"]
                    else "用浏览器把页面渲染出来之后，仍然没有找到像列表的结构",
                    "blocked": detail["blocked"],
                }
        else:
            # 空壳页已经试过"截它自己的接口"，再说"可能需要登录"就是误导了
            reason = (
                "这个页面的 HTML 里没有正文（纯 JS 渲染），页面自己发的接口这次也没截到数据。"
                "再点一次「重试」——这类站偶尔会漏发请求；一直这样的话把网址发我。"
                if capture_tried
                else "这个页面要靠 JS 渲染，但浏览器没能取到内容——可能需要登录，或者站点限制了自动化访问"
            )
            result = {"ok": False, "reason": reason, "blocked": None}
        method = "browser"

    if not result.get("ok"):
        detail = _diagnose(html, url, final_url=final_url)
        return {
            "ok": False,
            # 有确凿的拦截证据时，用拦截的结论——"没认出列表"会把人引到错误方向
            "reason": detail["reason"] if detail.get("blocked") else (result.get("reason") or detail["reason"]),
            "blocked": result.get("blocked") or detail["blocked"],
            "method": method,
        }

    # 空壳页上硬凑出来的那几条（导出、导入、恢复默认）不是数据。
    # 宁可把话说清楚，也不给一张看着像结果、实际全是界面按钮的表。
    # 单页来源（论坛详情）天然就只有一两条，别拿"条数太少"把真数据拦掉
    if shell and (result.get("rows_total") or 0) < 6 and not result.get("single_page_only"):
        return {
            "ok": False,
            "reason": "这个页面的正文是 JS 加载的（HTML 里只有「加载中」之类的占位），"
                      "页面上只找到 %d 条工具栏/菜单结构，不是真正的列表。"
                      "如果数据放在 js/data.js 这类文件或接口里，可以直接抓那个地址。"
                      % (result.get("rows_total") or 0),
            "method": method,
        }

    if result.get("source") == "embedded":
        return _crawl_embedded(
            result, url, max_pages, emit, profile, visible, method, fetcher.budget
        )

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
            # 广告位、占位卡片抽出来是空的：别让它占一行，把表格搞出个空行
            if not any(row.get(name) for name in ("标题", "链接")):
                continue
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

        next_html, _, _, _ = load_page(following, fetcher, render, profile=profile, visible=visible)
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
        "count": len(rows),
        "requested_pages": max(1, max_pages),
        "pages": pages_done,
        "stopped_reason": stopped_reason,
        "items_selector": result["items_selector"],
        "columns": columns,
        "fields": result["fields"],
        "rows": rows,
        "config": config,
    }
