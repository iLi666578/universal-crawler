"""HTTP 抓取层：UA、重试、退避、限速、编码嗅探。

这一层刻意不依赖浏览器。需要渲染的站点走 core/browser.py（W3 再加），
能在这一层解决的就不要动用 Chromium。
"""

from __future__ import annotations

import random
import re
import time
from collections import deque

import requests

try:  # 用本机真实浏览器版本拼 UA，版本号太旧本身就是个特征
    from .session import user_agent as _browser_ua

    DEFAULT_UA = _browser_ua()
except Exception:  # pragma: no cover - 环境异常时退回一个常见值
    DEFAULT_UA = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/142.0.0.0 Safari/537.36"
    )

_META_CHARSET = re.compile(rb"""charset=["']?\s*([a-zA-Z0-9_\-]+)""", re.I)


class BudgetExceeded(RuntimeError):
    """本次运行的请求数超了预算。宁可停下来把话说清楚，也不要硬顶着打。"""


class Budget:
    """请求预算 + 限流冷却。

    单个任务通常只要几次到几十次请求，但"一批关键词连着跑"很容易上百次，
    站点看到的是一串高速请求，于是开始 429、返回空列表。与其被抓了再人工等，
    不如自己排节拍：

    - `per_hour`：滑动一小时内的请求上限，超了就停（抛 BudgetExceeded），
      不是无限等——等一小时对用户来说和失败没区别；
    - `cool_down()`：被明确限流（429 / 接口返回"太频繁"）时退一段，次数有上限，
      免得在一个已经翻脸的站点上死磕。

    不接管 `Fetcher.delay` 的抖动：那是"别像机器"，这里是"别打疼对方"。
    """

    MAX_COOLDOWNS = 2
    MAX_COOLDOWN_SECONDS = 120.0

    def __init__(self, per_hour: int = 600) -> None:
        self.per_hour = max(1, int(per_hour))
        self._stamps: deque[float] = deque()
        self._cooldown_until = 0.0
        self.used = 0
        self.waited = 0.0
        self.cooldowns = 0

    def _trim(self, now: float) -> None:
        while self._stamps and now - self._stamps[0] > 3600:
            self._stamps.popleft()

    def acquire(self) -> None:
        now = time.monotonic()
        if now < self._cooldown_until:
            self.waited += self._cooldown_until - now
            time.sleep(self._cooldown_until - now)
            now = time.monotonic()

        self._trim(now)
        if len(self._stamps) >= self.per_hour:
            # 等到最早那条滑出窗口。等太久就不等了——那不是"稍等"，是失败。
            wait = 3600 - (now - self._stamps[0])
            if wait > 60:
                raise BudgetExceeded(
                    f"本次已发出 {self.used} 次请求，达到每小时 {self.per_hour} 次的上限，"
                    f"还需等 {wait / 60:.0f} 分钟才能继续。分时段抓，或把上限调大。"
                )
            self.waited += wait
            time.sleep(wait)
            now = time.monotonic()
            self._trim(now)

        self._stamps.append(now)
        self.used += 1

    def cool_down(self, seconds: float, reason: str = "") -> None:
        """被限流后主动退一段。返回是否还能继续。"""
        if self.cooldowns >= self.MAX_COOLDOWNS:
            raise BudgetExceeded(
                f"连续 {self.cooldowns} 次被限流（{reason or '服务器要求降速'}），"
                "先停手。等几分钟再跑，继续硬顶只会让封禁更久。"
            )
        seconds = max(1.0, min(float(seconds), self.MAX_COOLDOWN_SECONDS))
        self.cooldowns += 1
        self._cooldown_until = time.monotonic() + seconds
        self.waited += seconds

    def snapshot(self) -> dict:
        return {
            "requests": self.used,
            "waited": round(self.waited, 1),
            "cooldowns": self.cooldowns,
            "per_hour": self.per_hour,
        }


class FetchError(RuntimeError):
    """抓取失败，重试耗尽后抛出。

    刻意带上状态码和响应体：上层要靠它判断这次到底是限流、风控，
    还是地址写错了。只丢一句"抓取失败"的话，用户只能猜。
    """

    def __init__(self, message: str, status: int | None = None, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


def _body_of(resp: requests.Response) -> str:
    try:
        return decode(resp)
    except Exception:
        return ""


class Fetcher:
    def __init__(
        self,
        headers: dict | None = None,
        timeout: float = 20.0,
        retries: int = 3,
        delay: float = 0.8,
        jitter: float = 0.5,
        backoff: float = 1.8,
        budget: "Budget | None" = None,
    ) -> None:
        self.session = requests.Session()
        self.session.headers.update(
            {
                "User-Agent": DEFAULT_UA,
                "Accept": "text/html,application/json,application/xhtml+xml,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.6",
            }
        )
        if headers:
            self.session.headers.update(headers)
        self.timeout = timeout
        self.retries = max(1, retries)
        self.delay = delay
        self.jitter = max(0.0, jitter)
        self.backoff = backoff
        self.budget = budget or Budget()
        self._last_at = 0.0

    def _throttle(self) -> None:
        """全局最小请求间隔，别把人家站点打疼。

        加随机抖动是让节奏别像机器——固定 500ms 一次的等间隔请求本身就是特征。
        """
        if self.delay <= 0:
            return
        gap = time.monotonic() - self._last_at
        wait = self.delay + random.uniform(0, self.jitter)
        if gap < wait:
            time.sleep(wait - gap)
        self._last_at = time.monotonic()

    def get(self, url: str, params: dict | None = None) -> requests.Response:
        last: FetchError | None = None

        for attempt in range(1, self.retries + 1):
            self._throttle()
            # 预算在这里扣：不管这次成功还是失败，请求都已经发出去了
            self.budget.acquire()
            try:
                resp = self.session.get(url, params=params, timeout=self.timeout)
            except requests.RequestException as exc:
                last = FetchError(f"{type(exc).__name__}: {exc}")
            else:
                if resp.status_code < 400:
                    return resp

                last = FetchError(
                    f"HTTP {resp.status_code}",
                    status=resp.status_code,
                    body=_body_of(resp),
                )
                # 429 是明确的"你太快了"：按对方给的 Retry-After 退一段，
                # 连续被拒两次就停手，别在一个已经翻脸的站点上死磕。
                if resp.status_code == 429:
                    wait_for = _retry_after(resp.headers.get("Retry-After"))
                    self.budget.cool_down(wait_for, "HTTP 429")
                    if attempt < self.retries:
                        print(f"    ! 被限流，按预算冷却 {wait_for:.0f}s 后重试")
                        continue

                # 403 / 404 重试没有任何意义，只会让对方更确定你不是正常用户。
                # 只有限流和 5xx 值得等一会儿再试。
                if resp.status_code not in (408, 429) and resp.status_code < 500:
                    raise last

            if attempt < self.retries:
                wait = self.backoff ** attempt
                print(f"    ! 第 {attempt} 次失败（{last}），{wait:.1f}s 后重试")
                time.sleep(wait)

        raise last or FetchError(f"抓取失败 {url} params={params}")


def _retry_after(value: str | None, default: float = 30.0) -> float:
    """读 Retry-After。只有秒数形式可用，日期形式按默认值处理。"""
    if not value:
        return default
    try:
        return max(1.0, float(value.strip()))
    except (TypeError, ValueError):
        return default


def decode(resp: requests.Response) -> str:
    """按 Content-Type → meta charset → utf-8 → gbk 的顺序解码。

    requests 对 text/* 默认给 ISO-8859-1，直接 .text 会得到乱码，
    所以这里自己来。
    """
    content_type = resp.headers.get("Content-Type", "").lower()
    raw = resp.content

    if "json" in content_type or raw[:1] in (b"{", b"["):
        return raw.decode("utf-8", errors="replace")

    candidates: list[str] = []
    match = _META_CHARSET.search(raw[:4096])
    if match:
        candidates.append(match.group(1).decode("ascii", errors="ignore"))
    candidates += ["utf-8", "gbk", "gb18030"]

    for enc in candidates:
        if not enc or enc.lower() in ("iso-8859-1", "latin-1"):
            continue
        try:
            return raw.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue

    return raw.decode("utf-8", errors="replace")
