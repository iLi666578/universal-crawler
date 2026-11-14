"""把「抓到了但没内容」翻译成人能看懂的原因。

爬虫最让人困惑的不是报错，而是"成功但空表"：进度 100%、状态完成、
结果 0 条。用户只能猜是不是被反爬了。

这里的职责是把猜测变成结论，但**只在有证据时下结论**——误报比不说更糟，
它会让人跑去折腾代理换 IP，而真实原因可能只是站点改了字段名。

三类证据，按可信度排序：

1. HTTP 状态码：401 / 403 / 429 是明确的拒绝
2. 风控特征文案：只在响应体很小或状态码异常时才认，正文里提一句
   "验证码"不算被拦
3. 接口语义：返回码非 0，或成功但 data 为空
"""

from __future__ import annotations

import json
import re

from .jsonpath import query_all

_TAG = re.compile(r"<(script|style)[^>]*>.*?</\1>|<[^>]+>", re.S | re.I)
_SPACE = re.compile(r"\s+")

BLOCKED_KINDS = {"challenge", "forbidden", "rate_limit", "login"}

# 只在响应体小（或状态码异常）时才采信，避免把正文里提到"验证码"的新闻当拦截
CHALLENGE_MARKERS = (
    # 英文风控页
    "cf-browser-verification",
    "just a moment",
    "attention required",
    "checking your browser",
    "verify you are human",
    "enable javascript and cookies",
    "access denied",
    "request blocked",
    "too many requests",
    "rate limit exceeded",
    "unusual traffic",
    "captcha",
    # 中文风控页
    "人机验证",
    "滑动验证",
    "安全验证",
    "安全检测",          # 36氪：火山引擎 WAF 的"正在进行安全检测"
    "正在进行安全",
    "访问验证",
    "请求过于频繁",
    "访问过于频繁",
    "操作过于频繁",
    "访问受限",
    "异常流量",
    "安全拦截",
    "已拦截",
    # 京东风控页：标题写"京东验证"，正文里是 risk/static 的静态资源
    "京东验证",
    "risk_handler",
    "risk/static",
)

LOGIN_MARKERS = (
    "请先登录",
    "请登录后",
    "请您登录后",
    "登录知乎",
    "登录后查看",
    "登录后可",
    "login required",
    "sign in to continue",
)

# 登录框才有的说法。命中两个以上、且正文很短，基本可以断定是登录墙，
# 不再靠"页面够不够小"——知乎的登录页 HTML 有 175 KB，正文只有 519 字。
LOGIN_WALL_HINTS = (
    "验证码登录",
    "密码登录",
    "登录/注册",
    "扫码登录",
    "其他方式登录",
    "手机号登录",
    "获取短信验证码",
)

RISK_CODE_WORDS = (
    "频繁",
    "拦截",
    "限制",
    "风控",
    "验证",
    "forbidden",
    "denied",
    "blocked",
    "rate",
    "captcha",
)

SMALL_BODY = 120_000


def _visible_text(html: str) -> str:
    """去掉标签和脚本后的正文。

    风控/登录页的 HTML 可能几十 KB（一堆脚本），但正文只有"请登录后查看"
    这一行。只看 HTML 大小会把它们当成正常页面，漏掉拦截。
    """
    if not html:
        return ""
    return _SPACE.sub(" ", _TAG.sub(" ", html)).strip()


def _visible_len(html: str) -> int:
    return len(_visible_text(html))


def _mk(
    kind: str,
    title: str,
    message: str,
    hint: str = "",
    evidence: str = "",
) -> dict:
    return {
        "kind": kind,
        "title": title,
        "message": message,
        "hint": hint,
        "blocked": kind in BLOCKED_KINDS,
        "evidence": evidence[:120],
    }


def _snippet(text: str, word: str) -> str:
    """截一点上下文，出问题时能一眼看出是哪个页面的哪句话。"""
    index = text.lower().find(word.lower())
    if index < 0:
        return ""
    start = max(0, index - 30)
    return " ".join(text[start : index + len(word) + 40].split())


def _first(payload: dict, *keys):
    for key in keys:
        if key in payload:
            return payload[key]
    return None


# 被跳转时地址本身就是最硬的证据：这类页面往往只有一个跳转脚本，
# 正文里连"验证"两个字都没有。京东搜索会跳到
# `cfe.m.jd.com/privatedomain/risk_handler/...`，知乎热榜跳到
# `/account/unhuman?type=...&need_login=true`。
RISK_PATHS = (
    ("risk_handler", "challenge"),
    ("riskinfo", "challenge"),
    ("antispider", "challenge"),
    ("captcha", "challenge"),
    ("/unhuman", "login"),
    ("need_login", "login"),
    ("/account/login", "login"),
    ("/signin", "login"),
    ("/passport", "login"),
)


def from_url(url: str) -> dict | None:
    """按地址判断是不是被跳到了风控页/登录页。"""
    lowered = (url or "").lower()
    for marker, kind in RISK_PATHS:
        if marker not in lowered:
            continue
        if kind == "login":
            return _mk(
                "login",
                "被跳到了登录/验证页",
                f"请求最终落在 {marker} 上，拿到的是登录提示，不是列表内容。",
                "点「需要登录？先打开登录窗口」登录一次再抓；"
                "如果登录了还跳这里，说明对方要求人机验证，只能自己在浏览器里过。",
                url,
            )
        return _mk(
            "challenge",
            "被站点的风控挡住了",
            f"请求被重定向到 {marker}，拿到的是风控页，不是内容。",
            "勾选「真实窗口」重试；仍然被拦说明对方按网络/账号判定，"
            "程序不会去绕验证。",
            url,
        )
    return None


def _inspect_payload(payload, items_expr: str = "") -> dict:
    if not isinstance(payload, dict):
        return _mk(
            "empty_body",
            "接口什么都没返回",
            "接口返回的数据结构不是对象，可能是空响应或者被中间层拦了。",
            "先刷新一次页面确认接口正常，再重试。",
        )

    code = _first(payload, "status", "code", "ret", "errno", "error_code")
    message = str(
        _first(payload, "msg", "message", "errmsg", "errMsg", "error") or ""
    ).strip()
    ok = code in (None, 0, "0", 200, "200", True)

    if not ok:
        lowered = message.lower()
        if any(word in lowered for word in RISK_CODE_WORDS):
            return _mk(
                "challenge",
                "接口拒绝了这次请求",
                f"接口返回码 {code}：{message or '无说明'}，措辞是典型的风控/限流。",
                "等几分钟再试；如果一直这样，勾选「真实窗口」换一个真浏览器再抓。"
                "需要登录的内容请先走登录窗口。",
            )
        return _mk(
            "api_error",
            "接口返回了错误",
            f"接口返回码 {code}：{message or '无说明'}。",
            "多半是参数或签名变了，需要更新 adapters/ 里对应的 yaml。",
        )

    # 路径能不能命中，决定了是"接口真的空"还是"配置对不上"
    try:
        hits = query_all(payload, items_expr) if items_expr else []
    except Exception:
        hits = []

    if not hits:
        return _mk(
            "no_match",
            "接口有数据，但一条也没取到",
            f"接口本身返回了内容，按 source.items（{items_expr}）这个路径取不到条目。",
            "站点大概改了字段名或层级。这个不是反爬，更新 adapters/ 里的 yaml 就能修好。",
        )

    return _mk(
        "api_empty",
        "接口调用成功，但列表是空的",
        f"source.items（{items_expr}）这个路径存在，里面一条数据都没有。",
        "可能这个时间点确实没有新内容；也可能站点对未登录或异地访问返回空，"
        "可以先点「先登录」再抓一次。",
    )


def diagnose(status: int, body: str, kind: str = "html", items_expr: str = "") -> dict | None:
    """判断「0 条」到底是什么原因。正常情况下返回 None。

    status 是 HTTP 状态码，body 是响应正文，kind 是 adapter.kind（html / json），
    items_expr 用来区分"接口真空"和"路径写错了"。
    """
    text = body or ""
    lowered = text.lower()
    visible = _visible_text(text)
    # 页面小，或者可见文字极少——后者是风控页的典型特征：HTML 很大，正文只有一行
    small = len(text) < SMALL_BODY or len(visible) < 300

    # 登录墙：正文就是一张登录表单。知乎热榜渲染出来只有"验证码登录/密码登录/
    # 登录注册"，正文 500 多字，按"页面小"判不出来。
    if len(visible) < 1200:
        hits = sum(1 for word in LOGIN_WALL_HINTS if word in visible)
        if hits >= 2:
            return _mk(
                "login",
                "内容需要登录才能看",
                "页面渲染出来只有登录框，没有正文。",
                "点「需要登录？先打开登录窗口」登录一次，关掉窗口后再抓。",
                visible[:120],
            )

    if status == 401:
        return _mk(
            "login",
            "这个页面需要登录",
            "服务器返回 401，说明没带有效的登录态。",
            "点「需要登录？先打开登录窗口」，登录一次，关掉窗口后再抓。",
        )

    if status == 429:
        return _mk(
            "rate_limit",
            "请求太频繁，被限流了",
            "服务器返回 429，这个 IP 短时间内请求次数太多。",
            "等几分钟再抓，并把页数调小。换 IP 硬顶只会让封禁更久。",
        )

    if status == 403:
        return _mk(
            "forbidden",
            "被站点拒绝了（403）",
            "服务器直接返回 403。常见于风控判定、地区限制，或需要登录。",
            "先试「真实窗口」模式；仍然 403 就是对方不接受这个客户端，"
            "程序不会去绕验证。",
        )

    # 状态码正常也要看内容——很多风控页是 200 + 一张验证页
    if small:
        for word in CHALLENGE_MARKERS:
            if word in lowered:
                return _mk(
                    "challenge",
                    "疑似被反爬拦截",
                    f"返回的不是内容页，里面出现了风控特征：{word}。",
                    "勾选「真实窗口」重试——那是一个真的有窗口的浏览器，不是无头模式。"
                    "如果仍然拦，说明对方要求人工验证，只能自己在浏览器里过。",
                    _snippet(text, word),
                )
        for word in LOGIN_MARKERS:
            if word in lowered:
                return _mk(
                    "login",
                    "内容需要登录才能看",
                    f"页面里出现了「{word}」，拿到的是登录提示而不是列表。",
                    "点「需要登录？先打开登录窗口」登录一次，再抓。",
                    _snippet(text, word),
                )

    if kind == "json":
        try:
            payload = json.loads(text)
        except Exception:
            return _mk(
                "not_json",
                "接口返回的不是 JSON",
                "期望拿到接口数据，实际拿到的是网页或错误页。",
                "这个接口可能加了签名校验或者改了地址。可以先勾选「真实窗口」"
                "让真浏览器去请求，或者更新适配器里的接口参数。",
            )
        return _inspect_payload(payload, items_expr)

    if not text.strip():
        return _mk(
            "empty_body",
            "服务器返回了空内容",
            "响应体是空的，连错误页都没有。",
            "可能是网络被中断，或者对方直接断开了连接。重试一次看看。",
        )

    return None


def summarize(info: dict | None) -> str:
    """拼成一行能直接丢进错误框的话。"""
    if not info:
        return ""
    parts = [f"{info['title']}。{info['message']}"]
    if info.get("hint"):
        parts.append(info["hint"])
    return " ".join(parts)
