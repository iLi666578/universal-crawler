"""认出「页面拿不到、但接口是公开的」那类站点，直接给出接口地址。

为什么单独一个模块：这类判断天生带站点特征（就像 `embedded.IMAGE_BASES`
里有京东的 CDN 前缀），塞进通用识别器会把通用逻辑搅浑。这里只做一件事：
**输入页面 HTML 和地址，输出可能装着正文的接口地址**，取数和解析仍归
`embedded` / `universal`。

第一个支持的是 Flarum（论坛）。它的帖子页 `/d/<id>-<slug>` 打开只有
「正在加载…」，正文要等 `forum.js` 起来后再去 `/api/discussions/<id>`
拉。静态资源一慢，浏览器就永远停在加载中——但接口本身对匿名开放，
一个 GET 就能拿到标题、作者、正文、时间。
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

# Flarum 在页面里写 `"apiUrl":"https://////host///api"`——斜杠是转义的（这段 JSON
# 被塞在 JS 字符串里）。按未转义写法匹配会一个都找不到，这是第一版失败的原因。
_API_URL = re.compile(r'"apiUrl"\s*:\s*"(https?:\\?/\\?/[^"]+)"')
_DISCUSSION = re.compile(r"^/d/(\d+)")
_TAG_DISCUSSION = re.compile(r"^/t/[^/]+/(\d+)")


def flarum_api_urls(html: str, url: str) -> list[str]:
    """Flarum 帖子页 → 候选接口地址（按优先级）。

    两个候选：
    1. `discussions/<id>?include=posts,user`：一次拿到主贴 + 回复 + 作者；
    2. `posts?filter[discussion]=<id>&include=user`：前者不含 posts 时的退路。

    认不出来就返回空列表——调用方据此走原来的路，不会误伤别的站。
    """
    if "apiUrl" not in html:
        return []

    match = _API_URL.search(html)
    if not match:
        return []
    api = match.group(1).replace("\\/", "/").rstrip("/")

    path = urlparse(url).path
    found = _DISCUSSION.match(path) or _TAG_DISCUSSION.match(path)
    if not found:
        # 论坛首页/列表页也能读：`discussions` 就是帖子列表，
        # 但那条路会翻页、排序，先不做——只处理能一步拿到正文的详情页。
        return []

    discussion_id = found.group(1)
    return [
        f"{api}/discussions/{discussion_id}?include=posts,user",
        f"{api}/posts?filter[discussion]={discussion_id}&include=user",
    ]
