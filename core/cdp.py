"""通过 DevTools 协议取页面 DOM，以及真的去点「下一页」。

为什么不继续用 `--dump-dom`：那个开关只在无头模式下生效，而有些站点专门拦无头。
用 CDP 就能开一个**真的有窗口**的浏览器——它本来就是真浏览器，没有"伪装"这回事。

顺带解决了另一个老问题：能等到 `document.readyState === 'complete'` 再取，
比 `--virtual-time-budget` 拍脑袋定一个等待时间靠谱。

另外提供了 `grab_paged`：对「按钮翻页 / 滚动加载」的站点，直接让浏览器点按钮或滚到底，
等内容长出来了再读 DOM。这类站点没有可拼的 `&page=`，只能这么办。
"""

from __future__ import annotations

import json
import os
import subprocess
import time
import urllib.request
from contextlib import contextmanager

from .session import find_browser

DEVTOOLS_FILE = "DevToolsActivePort"
MAX_HTML = 24 * 1024 * 1024

# 按钮的文字特征。只认「明确的翻页/加载」词，不认光秃秃的「更多」——
# 那个太容易撞上「了解更多」这类营销文案，点了反而跳走。
NEXT_WORDS = ("下一页", "下页", "加载更多", "查看更多", "展开更多", "next", "load more", "show more", "older")


@contextmanager
def _session(url: str, profile_dir: str, headed: bool, launch_timeout: float = 15.0):
    """起浏览器 → 连上 CDP → 用完杀掉整棵进程树。"""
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

  const nodes = Array.from(document.querySelectorAll('a,button,[role=button]'));
  for (const n of nodes) {
    const t = (n.textContent || '').trim();
    if (!t || t.length > 12) continue;
    if (n.disabled || n.getAttribute('aria-disabled') === 'true') continue;
    const low = t.toLowerCase();
    if (!words.some(w => low.includes(w))) continue;
    if (!hinted(n)) continue;
    n.click();
    return 'click:' + t;
  }

  window.scrollTo(0, document.body.scrollHeight);
  return 'scroll';
})()
""" % json.dumps(list(NEXT_WORDS), ensure_ascii=False)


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
