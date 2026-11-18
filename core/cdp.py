"""通过 DevTools 协议取页面 DOM，以及真的去点「下一页」。

为什么不继续用 `--dump-dom`：那个开关只在无头模式下生效，而有些站点专门拦无头。
用 CDP 就能开一个**真的有窗口**的浏览器——它本来就是真浏览器，没有"伪装"这回事。

顺带解决了另一个老问题：能等到 `document.readyState === 'complete'` 再取，
比 `--virtual-time-budget` 拍脑袋定一个等待时间靠谱。

另外提供了 `grab_paged`：对「按钮翻页 / 滚动加载」的站点，直接让浏览器点按钮或滚到底，
等内容长出来了再读 DOM。这类站点没有可拼的 `&page=`，只能这么办。
"""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import threading
import time
import urllib.request
from contextlib import contextmanager

from .session import find_browser

DEVTOOLS_FILE = "DevToolsActivePort"
MAX_HTML = 24 * 1024 * 1024

# 按钮的文字特征。只认「明确的翻页/加载」词，不认光秃秃的「更多」——
# 那个太容易撞上「了解更多」这类营销文案，点了反而跳走。
NEXT_WORDS = ("下一页", "下页", "加载更多", "查看更多", "展开更多", "next", "load more", "show more", "older")


# 同时最多开几个浏览器。批量和翻页都会开，不设上限的话内存和风控都会崩。
_BROWSER_SLOTS = threading.Semaphore(max(1, int(os.environ.get("CRAWL_BROWSER_SLOTS", "3"))))


@contextlib.contextmanager
def browser_slot():
    """占一个浏览器名额；拿不到就排队，不是失败。"""
    _BROWSER_SLOTS.acquire()
    try:
        yield
    finally:
        _BROWSER_SLOTS.release()


@contextmanager
def _session(url: str, profile_dir: str, headed: bool, launch_timeout: float = 15.0):
    """起浏览器 → 连上 CDP → 用完杀掉整棵进程树。"""
    with browser_slot():
        yield from _session_impl(url, profile_dir, headed, launch_timeout)


def _session_impl(url: str, profile_dir: str, headed: bool, launch_timeout: float = 15.0):
    browser = find_browser()
    if not browser:
        yield None
        return

    args = [
        browser,
        f"--user-data-dir={profile_dir}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-extensions",
        "--mute-audio",
        "--remote-debugging-port=0",
        "--window-size=1440,900",
        "--lang=zh-CN",
        url,
    ]
    if not headed:
        args[1:1] = ["--headless=new", "--disable-gpu", "--hide-scrollbars",
                     "--disable-background-networking"]

    flags = 0 if headed else getattr(subprocess, "CREATE_NO_WINDOW", 0)

    # 上次被强杀时会留下一个 DevToolsActivePort，里面是**已经死掉**的端口。
    # _wait_port 一看到文件就返回，于是连上去立刻失败——表现为"浏览器起不来"。
    try:
        os.remove(os.path.join(profile_dir, DEVTOOLS_FILE))
    except OSError:
        pass

    try:
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                creationflags=flags)
    except OSError:
        yield None
        return

    try:
        port = _wait_port(profile_dir, launch_timeout)
        socket_url = _page_socket(port) if port else None
        if not socket_url:
            yield None
            return

        from websockets.sync.client import connect

        with connect(socket_url, open_timeout=8, close_timeout=3,
                     max_size=MAX_HTML, proxy=None) as ws:
            yield ws
    except Exception:
        yield None
    finally:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True, timeout=10,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except Exception:
            pass


def _wait_port(profile_dir: str, timeout: float = 15.0) -> int | None:
    """Chromium 启动后会把调试端口写进配置目录的 DevToolsActivePort。"""
    marker = os.path.join(profile_dir, DEVTOOLS_FILE)
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(marker):
            try:
                with open(marker, encoding="utf-8") as fh:
                    return int(fh.readline().strip())
            except (OSError, ValueError):
                pass
        time.sleep(0.15)
    return None


def _page_socket(port: int, timeout: float = 6.0) -> str | None:
    url = f"http://127.0.0.1:{port}/json/list"
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                targets = json.loads(resp.read().decode("utf-8"))
            for target in targets:
                if target.get("type") == "page" and target.get("webSocketDebuggerUrl"):
                    return target["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.2)
    return None


def _rpc(ws, message_id: int, method: str, params: dict, timeout: float = 8.0):
    """发一条 CDP 命令，跳过无关事件，直到拿到同 id 的响应。"""
    ws.send(json.dumps({"id": message_id, "method": method, "params": params}))
    deadline = time.monotonic() + timeout
    while True:
        left = deadline - time.monotonic()
        if left <= 0:
            return None
        try:
            raw = ws.recv(timeout=min(left, 3))
        except TimeoutError:
            continue
        data = json.loads(raw)
        if data.get("id") == message_id:
            return data


_EVAL_ID = [100]


def _eval(ws, expression: str, timeout: float = 10.0, by_value: bool = True):
    _EVAL_ID[0] += 1
    reply = _rpc(ws, _EVAL_ID[0], "Runtime.evaluate",
                 {"expression": expression, "returnByValue": by_value,
                  "awaitPromise": True},
                 timeout=timeout)
    result = ((reply or {}).get("result") or {}).get("result", {})
    return result.get("value")


def _wait_ready(ws, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _eval(ws, "document.readyState") == "complete":
            return
        time.sleep(0.3)


def _html(ws) -> str | None:
    value = _eval(ws, "document.documentElement.outerHTML", timeout=15)
    return value if isinstance(value, str) else None


# 内容有没有长出来。知道条目选择器就数条目，最准；
# 不知道才退回到「文本长度 + 元素个数」，那个容易被懒加载图片之类的无关变化骗到。
def _metric_expr(item_selector: str | None) -> str:
    if item_selector:
        return "(document.querySelectorAll(%s).length)" % json.dumps(item_selector, ensure_ascii=False)
    return "(document.body.innerText.length + document.body.getElementsByTagName('*').length)"

# 先找「下一页 / 加载更多」按钮点它，找不到就滚到底。
# 文字和 class/id 必须同时命中，或者它的祖先容器像分页控件——
# 只看文字会点到「了解更多」这种营销链接，一跳走就再也抓不到了。
_ADVANCE_JS = """
(() => {
  const words = %s;
  const hinted = (node) => {
    let cur = node;
    for (let i = 0; i < 4 && cur; i++) {
      const mark = ((cur.className || '') + ' ' + (cur.id || '') + ' ' + (cur.getAttribute('rel') || '')).toString();
      if (/(next|more|load|pagination|pager)/i.test(mark)) return true;
      cur = cur.parentElement;
    }
    return false;
  };

  const usable = (n) => {
    const t = (n.textContent || '').trim();
    if (!t || t.length > 12) return false;
    if (n.disabled || n.getAttribute('aria-disabled') === 'true') return false;
    const low = t.toLowerCase();
    if (!words.some(w => low.includes(w))) return false;
    return hinted(n);
  };

  const click = (n) => {
    n.click();
    return 'click:' + (n.textContent || '').trim();
  };

  for (const n of document.querySelectorAll('a,button,[role=button]')) {
    if (usable(n)) return click(n);
  }

  // 分页控件常常是自家写的 <div>/<span>，上面那轮一个都匹配不到。
  // 这里才放宽标签，但仍要求「文字很短 + 子元素很少 + 容器像分页」，
  // 免得一冲动点到整块卡片的容器上。
  for (const n of document.querySelectorAll('div,span,li,i')) {
    if (n.children.length > 3) continue;
    if (usable(n)) return click(n);
  }

  window.scrollTo(0, document.body.scrollHeight);
  return 'scroll';
})()
""" % json.dumps(list(NEXT_WORDS), ensure_ascii=False)


# 在页面里挂一个抓包钩子。SSR 站点首屏数据写在 <script> 里，后面几页
# 由 XHR 拉——点一下按钮，把这个响应截下来，比再解析一遍渲染后的 DOM 干净：
# 渲染后的标题常是整张卡片（标题 + 价格 + 店铺）拼起来的一坨。
_CAPTURE_JS = """
(() => {
  if (window.__caught) return 'already';
  window.__caught = [];
  const push = (url, text) => {
    if (!text) return;
    const t = text.trim();
    if (!(t.startsWith('{') || t.startsWith('['))) return;
    window.__caught.push({url: String(url), body: t.slice(0, 3000000)});
  };
  const of = window.fetch;
  if (of) {
    window.fetch = function(...args) {
      return of.apply(this, args).then(r => {
        try { r.clone().text().then(t => push(r.url, t)).catch(() => {}); } catch (e) {}
        return r;
      });
    };
  }
  const oo = XMLHttpRequest.prototype.open;
  const os = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(m, u, ...rest) {
    this.__u = u;
    return oo.call(this, m, u, ...rest);
  };
  XMLHttpRequest.prototype.send = function(...args) {
    this.addEventListener('load', () => {
      try {
        if (!this.responseType || this.responseType === 'text') push(this.__u, this.responseText);
      } catch (e) {}
    });
    return os.apply(this, args);
  };
  return 'ok';
})()
"""

CAUGHT_LEN = "window.__caught ? window.__caught.length : 0"

# 翻页接口拒绝时退多久。十几秒是实测"能缓过来"的量级，再长就属于等封禁解除了。
COOLDOWN_SECONDS = 15.0


def _wait_growth(ws, before, expr: str, timeout: float = 10.0, strict: bool = False) -> bool:
    """等页面内容变多。strict=True 时至少要涨一个（数条目），否则允许 2% 的波动。"""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        time.sleep(0.45)
        now = _eval(ws, expr)
        if not isinstance(now, (int, float)) or not isinstance(before, (int, float)):
            continue
        need = before + 1 if strict else max(before * 1.02, before + 1)
        if now >= need:
            return True
    return False


def grab(url: str, profile_dir: str, headed: bool = False, timeout: float = 35.0) -> str | None:
    """打开 url，等加载完，返回 document.documentElement.outerHTML。"""
    with _session(url, profile_dir, headed) as ws:
        if ws is None:
            return None
        _wait_ready(ws, timeout)
        time.sleep(0.8)  # 让首屏的异步请求再落一会儿
        return _html(ws)


def grab_paged(
    url: str,
    profile_dir: str,
    pages: int = 1,
    headed: bool = False,
    timeout: float = 35.0,
    step_wait: float = 10.0,
    item_selector: str | None = None,
) -> list[str]:
    """按钮翻页 / 滚动加载专用：点一次（或滚一次）读一份 DOM。

    item_selector 传进来就用「条目数变多」判断翻页成功，否则用页面体积兜底。

    返回的每一份都是**当时的完整页面**，所以后面几份包含前面已经加载的内容。
    调用方按主键去重就行，不需要额外处理。

    第一次拿不到增长就停——宁可少抓几页，也别在一个点不动的按钮上死循环。
    """
    snapshots: list[str] = []
    expr = _metric_expr(item_selector)
    strict = bool(item_selector)

    with _session(url, profile_dir, headed) as ws:
        if ws is None:
            return snapshots

        _wait_ready(ws, timeout)
        time.sleep(0.8)

        first = _html(ws)
        if first:
            snapshots.append(first)
        if pages <= 1:
            return snapshots

        for _ in range(1, pages):
            before = _eval(ws, expr)
            if not isinstance(before, (int, float)):
                break

            # 一次滚动未必能触发加载：有的站点要滚到底部的观察哨才发请求，
            # 有的要连滚两次。所以给它最多三次机会，都长不出来才收手。
            grown = False
            for _attempt in range(3):
                action = _eval(ws, _ADVANCE_JS, timeout=8)
                if not action:
                    break
                if _wait_growth(ws, before, expr, timeout=6, strict=strict):
                    grown = True
                    break
            if not grown:
                break

            time.sleep(0.4)
            html = _html(ws)
            if not html or html == snapshots[-1]:
                break
            snapshots.append(html)

    return snapshots


def _collect(ws, start: int, accept, wait: float) -> tuple[list[str], bool]:
    """收下 start 之后新抓到的响应，只留 accept 认可的。

    返回 (认可的响应, 是否收到过响应)。第二项用来区分两种失败：
    「站点回了，但不是数据」（再点一次也没用）和「压根没发请求」
    （可能点空了，值得重试）。混成一种的话，被拒时要白等两轮超时。

    一次翻页往往不止一个请求：商品接口、埋点、筛选统计都会发。
    谁先回来不一定，所以不能"等到第一条就收工"——那条很可能是埋点。
    """
    deadline = time.monotonic() + wait
    saw = False
    while time.monotonic() < deadline:
        time.sleep(0.4)
        total = _eval(ws, CAUGHT_LEN)
        if not isinstance(total, (int, float)) or total <= start:
            continue
        chunk = _eval(ws, "window.__caught.slice(%d).map(c => c.body)" % start, timeout=25)
        if not isinstance(chunk, list):
            continue
        fresh = [item for item in chunk if isinstance(item, str)]
        if accept is None:
            return fresh, True
        good = [item for item in fresh if accept(item)]
        if good:
            return good, True
        # 有响应但都不是数据。给它一秒缓冲——商品接口通常比埋点慢一点，
        # 别在埋点刚回来的时候就把这一页判死。
        saw = True
        time.sleep(1.0)
        chunk = _eval(ws, "window.__caught.slice(%d).map(c => c.body)" % start, timeout=25)
        if isinstance(chunk, list):
            good = [item for item in chunk if isinstance(item, str) and accept(item)]
            if good:
                return good, True
        return [], True
    return [], saw


def grab_json_initial(
    url: str,
    profile_dir: str,
    headed: bool = False,
    wait: float = 8.0,
    timeout: float = 35.0,
) -> list[str] | None:
    """打开页面，把它首屏自己发的 JSON 请求全截下来。

    有些站（MSN、不少资讯流）HTML 里一个字都没有，渲染也永远是空的——
    因为正文是前端拿到接口数据后才画的。但那些接口对匿名开放，
    让页面自己发一次，我们把响应收下来就行。

    必须在**导航之前**挂 hook（`Page.addScriptToEvaluateOnNewDocument`）：
    页面一加载就把请求发完了，事后再注入什么都抓不到。

    返回：截到的响应体列表；浏览器起不来返回 None（和"跑了但没截到"分开）。
    """
    with _session("about:blank", profile_dir, headed) as ws:
        if ws is None:
            return None

        _rpc(ws, 9201, "Page.enable", {})
        hook = _rpc(ws, 9202, "Page.addScriptToEvaluateOnNewDocument",
                    {"source": _CAPTURE_JS}, timeout=10)
        if hook is None:
            return []
        _rpc(ws, 9203, "Page.navigate", {"url": url}, timeout=15)

        _wait_ready(ws, timeout)

        # 首屏常常连着发好几个请求，等到数量不再增长再收
        last = -1
        stable = 0
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            time.sleep(0.5)
            now = _eval(ws, CAUGHT_LEN)
            now = int(now) if isinstance(now, (int, float)) else 0
            stable = stable + 1 if now == last else 0
            last = now
            if now and stable >= 2:
                break

        if not last:
            return []
        chunk = _eval(ws, "window.__caught.map(c => c.body)", timeout=25)
        return [item for item in chunk if isinstance(item, str)] if isinstance(chunk, list) else []


def grab_json_pages(
    url: str,
    profile_dir: str,
    pages: int = 1,
    headed: bool = False,
    timeout: float = 35.0,
    step_wait: float = 10.0,
    accept=None,
    budget=None,
) -> list[str] | None:
    """点「下一页」，把页面自己发的 JSON 响应收下来。

    accept(body) 用来判断"这条响应是不是我要的数据"——由调用方给，
    因为只有它知道什么算记录。埋点、筛选统计那类 JSON 必须先剔掉，
    否则它们会比商品接口回来得更早，把真正的数据挤掉。

    budget 传进来时，遇到"站点回了但没数据"会冷却一段再点一次——
    这类拒绝多半是限流，隔十几秒往往就过了；连着拒两次就别再顶了。

    - 返回 None：浏览器没起来（没装、或配置目录被占用），翻页这件事没做成；
    - 返回 []：浏览器跑了，但一页有效数据都没截到（接口为空 / 站点不用接口翻页）。
    两种情况给用户的解释完全不同，不能都写成"没数据"。
    """
    bodies: list[str] = []
    if pages <= 1:
        return bodies

    with _session(url, profile_dir, headed) as ws:
        if ws is None:
            return None

        _wait_ready(ws, timeout)
        # 首屏是 SSR 出来的，Vue 还要再挂一次事件。挂完之前点「下一页」是空点，
        # 什么都没发生也不会报错——所以这里多等一拍。
        time.sleep(1.6)

        hooked = False
        for _ in range(3):
            if _eval(ws, _CAPTURE_JS) in ("ok", "already"):
                hooked = True
                break
            time.sleep(0.6)
        if not hooked:
            return bodies

        consumed = 0
        for _ in range(1, pages):
            if not isinstance(_eval(ws, CAUGHT_LEN), (int, float)):
                break

            # 一次点击可能落在事件还没绑好的时候，给它两次机会；
            # 但站点已经明确回了"没数据"就不重试，干等没有意义。
            fresh: list[str] = []
            for _attempt in range(2):
                if not _eval(ws, _ADVANCE_JS, timeout=8):
                    break
                fresh, saw = _collect(ws, consumed, accept, step_wait)
                if fresh:
                    break
                if not saw:
                    # 连请求都没发出去：多半是点空了，再点一次值得
                    continue
                # 回了，但回的不是数据。多半是限流，退一段再点一次。
                if _attempt == 0 and budget is not None:
                    budget.cool_down(COOLDOWN_SECONDS, "翻页接口拒绝")
                    time.sleep(COOLDOWN_SECONDS)
                    continue
                break
            if not fresh:
                break

            bodies.extend(fresh)
            consumed = _eval(ws, CAUGHT_LEN) or consumed
            # 连点会触发站点的限流（京东热卖的翻页接口连点几次就开始返 400）。
            # 两秒的间隔实测能连着翻几页，也差不多是正常人翻页的速度。
            time.sleep(2.0)

    return bodies
