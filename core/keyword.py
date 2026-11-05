"""关键词命中与段落定位。

只处理「已经抓到的条目」，不负责去站点里搜索——后者每家接口都不一样，
应该由站点适配器单独配，不该塞进通用识别链路。

两个设计前提：
1. 抓全量、标注命中，绝不「只抓命中的行」。否则换个关键词就得重抓，
   而且「0 条命中」会和「抓取失败」长得一模一样。
2. 段落索引以 `_paragraphs` 挂在行里。CsvSink 用 extrasaction="ignore"，
   下划线字段不会写进 CSV，/rows 输出前也会剥掉，不会把整篇正文塞给前端。
"""

from __future__ import annotations

import re
from urllib.parse import quote

BLOCK_TAGS = (
    "p", "li", "h1", "h2", "h3", "h4", "h5", "h6",
    "blockquote", "pre", "td", "dd", "dt",
)
CONTEXT = 40
HIT_COLUMNS = ("命中片段", "命中位置", "命中次数", "原文")
MAX_PARAGRAPHS = 80


def fold(text: str) -> str:
    """全角转半角 + 大小写折叠。长度不变，命中位置能直接映射回原文。"""
    return "".join(
        chr(ord(ch) - 0xFEE0) if 0xFF01 <= ord(ch) <= 0xFF5E else ch
        for ch in text
    ).lower()


def parse_keywords(text: str) -> list[str]:
    """空格 / 逗号 / 顿号 / 分号分隔，去重且保持输入顺序。中文不分词。"""
    if not text:
        return []
    parts = re.split(r"[\s,，、;；]+", text.strip())
    return [p for p in dict.fromkeys(parts) if p]


def split_paragraphs(node) -> list[str]:
    """把一个列表条目的 DOM 节点切成段落文本。

    优先按块级标签切；纯 div 卡片没有 p/li 时退回整条文本。
    嵌套标签会产生重复文本，用集合去重。
    """
    if node is None:
        return []
    blocks = node.find_all(BLOCK_TAGS)
    if not blocks:
        blocks = [node]
    out: list[str] = []
    seen: set[str] = set()
    for block in blocks:
        text = " ".join(block.get_text(" ", strip=True).split())
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
        if len(out) >= MAX_PARAGRAPHS:
            break
    if not out:
        text = " ".join(node.get_text(" ", strip=True).split())
        if text:
            out.append(text)
    return out


def _fallback_paragraphs(row: dict) -> list[str]:
    """适配器模式没有 DOM 节点，就用已有字段各成一段。"""
    out = []
    for key, value in row.items():
        if key.startswith("_") or not isinstance(value, str):
            continue
        if value and not value.startswith("http"):
            out.append(" ".join(value.split()))
    return out


def match_paragraphs(paragraphs: list[str], keywords: list[str], mode: str = "any") -> dict | None:
    """返回第一处命中的上下文信息；没命中返回 None。

    mode=all 时要求每个关键词都至少出现一次（不必在同一段）。
    """
    if not keywords or not paragraphs:
        return None
    words = [(raw, folded) for raw in keywords for folded in (fold(raw),) if folded]
    if not words:
        return None

    hits = 0
    matched: set[str] = set()
    first: tuple | None = None
    for index, para in enumerate(paragraphs, 1):
        folded_para = fold(para)
        for raw, word in words:
            start = 0
            while word:
                pos = folded_para.find(word, start)
                if pos < 0:
                    break
                hits += 1
                matched.add(word)
                if first is None:
                    first = (index, pos, para, para[pos : pos + len(word)])
                start = pos + len(word)

    if not hits or (mode == "all" and len(matched) < len(words)):
        return None

    index, pos, para, surface = first
    width = len(surface) or 1
    begin = max(0, pos - CONTEXT)
    end = min(len(para), pos + width + CONTEXT)
    snippet = para[begin:end].strip()
    if begin > 0:
        snippet = "…" + snippet
    if end < len(para):
        snippet += "…"
    return {
        "snippet": snippet,
        "paragraph": index,
        "hits": hits,
        "surface": surface,
    }


def _hit_field(row: dict, keywords: list[str]) -> str:
    """标出命中落在哪个字段，标题命中和正文命中的证据强度不一样。"""
    for key in ("标题", "摘要", "正文", "内容", "描述"):
        value = row.get(key)
        if not isinstance(value, str) or not value:
            continue
        folded = fold(value)
        if any(fold(word) in folded for word in keywords):
            return key
    return ""


def _text_fragment_url(url: str, surface: str) -> str:
    """Chromium 内核浏览器支持 #:~:text=，打开原文时自动滚到并高亮那句话。"""
    if not url or "#" in url or not surface:
        return url
    return url + "#:~:text=" + quote(surface, safe="")


def annotate(row: dict, keywords: list[str], mode: str = "any") -> dict | None:
    """给一行算出命中附加列。不匹配返回 None，不原地改 row。"""
    paragraphs = row.get("_paragraphs") or _fallback_paragraphs(row)
    info = match_paragraphs(paragraphs, keywords, mode)
    if not info:
        return None

    position = "第 %d 段" % info["paragraph"]
    field = _hit_field(row, keywords)
    if field:
        position += " · " + field

    url = row.get("链接") or row.get("原文") or ""
    return {
        "命中片段": info["snippet"],
        "命中位置": position,
        "命中次数": info["hits"],
        "原文": _text_fragment_url(str(url), info["surface"]) if url else "",
    }


def public_row(row: dict) -> dict:
    """下发前端前剥掉内部索引字段。"""
    return {k: v for k, v in row.items() if not k.startswith("_")}
