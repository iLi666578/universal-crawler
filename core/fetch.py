"""HTTP 抓取层：UA、重试、退避、限速、编码嗅探。

这一层刻意不依赖浏览器。需要渲染的站点走 core/browser.py（W3 再加），
能在这一层解决的就不要动用 Chromium。
"""

from __future__ import annotations

import random
import re
import time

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
                # 403 / 404 重试没有任何意义，只会让对方更确定你不是正常用户。
                # 只有限流和 5xx 值得等一会儿再试。
                if resp.status_code not in (408, 429) and resp.status_code < 500:
                    raise last

            if attempt < self.retries:
                wait = self.backoff ** attempt
                print(f"    ! 第 {attempt} 次失败（{last}），{wait:.1f}s 后重试")
                time.sleep(wait)

        raise last or FetchError(f"抓取失败 {url} params={params}")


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
