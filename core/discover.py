"""从任意页面里猜出「列表在哪、每条有哪些字段」。

思路：

1. 把每个元素的直接子节点按 (标签名, class 集合) 分组
2. 同构节点 >= 3 个的组算候选，用文本长度、数量、结构一致性、链接质量打分
3. 得分最高的组就是列表，组里每个节点就是一条记录
4. 在条目内部找标题、链接、时间、价格、图片、摘要
5. 把这些节点反推成 CSS 选择器，并在所有条目上验证

第 5 步是关键：选择器不是「第一条能取到」就行，必须在大多数条目上都能取到，
否则用户会看到表格第一行有值、后面全空。

选择器也不该用 nth-of-type 硬编码位置——站点一改版就全废。所以按
「自身 class → 祖先 class + 自身」的顺序逐个尝试，取第一个能稳定命中的。
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from typing import Any

from bs4 import BeautifulSoup

SKIP_TAGS = {
    "script", "style", "noscript", "svg", "path", "br", "hr",
    "meta", "link", "iframe", "template", "head", "source",
}

BOILERPLATE_HINTS = (
    "nav", "menu", "header", "footer", "breadcrumb", "crumb",
    "sidebar", "aside", "share", "comment", "advert", "ad-",
    # 弹窗类：登录框、引导层里也常有一堆重复结构，最容易误判成列表
    "modal", "dialog", "popup", "mask", "login", "toast", "guide-layer",
)

BAD_IMAGE_HINTS = ("avatar", "portrait", "author", "logo", "icon", "emoji", "qrcode", "qr-")
GOOD_IMAGE_HINTS = ("cover", "thumb", "photo", "pic", "image", "img", "banner", "poster")

DATE_RE = re.compile(
    r"20\d{2}\s?[-/年.]\s?\d{1,2}\s?[-/月.]\s?\d{1,2}\s?日?"
    r"|\d{1,2}\s?[-/月]\s?\d{1,2}\s?日?"
    r"|\d+\s*(?:分钟|小时|天)\s*前"
    r"|(?:昨天|前天)\s?\d{0,2}:?\d{0,2}"
)
PRICE_RE = re.compile(r"[¥￥$]\s?\d[\d,]*(?:\.\d+)?|\d+(?:\.\d{1,2})?\s?元")

FIELD_ORDER = ["标题", "链接", "时间", "价格", "图片", "摘要"]


# ---------------------------------------------------------------- 基础


def _classes(node) -> list[str]:
    """真实 class 名，用于生成选择器。

    按长度排序：短的多半是结构性的（news / item / card），
    长且带数字的往往是动态生成的，首选短的那个更稳。
    """
    raw = node.get("class") or []
    out = []
    for name in raw:
        if not name or not re.fullmatch(r"[A-Za-z][\w-]{0,39}", name):
            continue
        out.append(name)
    return sorted(out, key=lambda name: (len(name), name))


def _norm_class(name: str) -> str:
    """去掉数字，把 news517668443637429336 归一成 news。

    很多站点把主键拼进 class（列表页尤其常见），不归一化的话
    每一条记录都会被当成一个独立分组，列表就永远识别不出来。
    """
    stripped = re.sub(r"\d+", "", name)
    stripped = re.sub(r"-{2,}", "-", stripped).strip("-_")
    return stripped[:40]


def _sig(node) -> tuple:
    normalized = {_norm_class(name) for name in _classes(node)}
    normalized.discard("")
    return (node.name, tuple(sorted(normalized)))


def _text(node) -> str:
    return node.get_text(" ", strip=True)


def _shape(node, depth: int = 2) -> Counter:
    counter: Counter = Counter()

    def walk(current, level: int) -> None:
        for child in current.children:
            name = getattr(child, "name", None)
            if not name or name in SKIP_TAGS:
                continue
            counter[name] += 1
            if level < depth:
                walk(child, level + 1)

    walk(node, 1)
    return counter


def _similarity(a: Counter, b: Counter) -> float:
    if not a or not b:
        return 0.0
    keys = set(a) | set(b)
    inter = sum(min(a[k], b[k]) for k in keys)
    union = sum(max(a[k], b[k]) for k in keys)
    return inter / union if union else 0.0


def _in_boilerplate(node) -> bool:
    current = node
    for _ in range(5):
        if current is None or getattr(current, "name", None) in (None, "html"):
            break
        marker = " ".join([current.name or ""] + _classes(current)).lower()
        if any(hint in marker for hint in BOILERPLATE_HINTS):
            return True
        current = current.parent
    return False


def _good_links(group: list) -> float:
    """条目里「像个文章链接」的比例：有 href、文本够长、不是 javascript:。"""
    good = 0
    for node in group:
        for anchor in node.find_all("a", href=True):
            href = anchor["href"].strip()
            if href.startswith(("javascript:", "#", "mailto:")):
                continue
            if len(_text(anchor)) >= 4:
                good += 1
                break
    return good / len(group)


# ---------------------------------------------------------------- 打分选组


def _has_inner_list(node) -> bool:
    """条目里还嵌着一个「像列表的东西」，说明这是外壳不是条目。

    只检查直接子节点不够——常见的坏识别是把「标题 + 5 条链接」的整块
    当成一条记录，所以要往下再看一层。
    """
    for parent in node.find_all(True):
        children = [c for c in parent.children if getattr(c, "name", None)]
        if len(children) < 3:
            continue
        buckets: dict[tuple, list] = defaultdict(list)
        for child in children:
            buckets[_sig(child)].append(child)
        for group in buckets.values():
            if len(group) < 3:
                continue
            avg = sum(len(_text(g)) for g in group) / len(group)
            if avg >= 10 and _good_links(group) >= 0.5:
                return True
    return False


def _score_group(group: list) -> float:
    n = len(group)
    if n < 3 or n > 400:
        return 0.0

    texts = [_text(node) for node in group]
    lengths = [len(t) for t in texts]
    avg = sum(lengths) / n

    if avg < 10:
        return 0.0

    spread = sum(abs(length - avg) for length in lengths) / n
    consistency = max(0.0, 1 - spread / max(avg, 1))

    ref = _shape(group[0])
    shape_sim = sum(_similarity(ref, _shape(node)) for node in group[1:]) / max(n - 1, 1)

    link_ratio = _good_links(group)

    # 真正的列表通常有 5 条以上；3~4 条的多半是侧栏卡片
    count_score = min(n, 30) / 30
    if n < 5:
        count_score *= 0.55

    # 中文标题 20~30 字就算完整的了，再长不加分。
    # 之前按 60 字饱和，导致"5 条英文长标题"压过"24 条中文新闻"。
    length_score = min(avg, 30) / 30

    score = (
        0.30 * length_score
        + 0.26 * count_score
        + 0.22 * shape_sim
        + 0.12 * consistency
        + 0.10 * link_ratio
    )

    if link_ratio < 0.5:
        score *= 0.6

    # 每条里面还套着一个小列表，说明这是外壳不是条目
    inner = sum(1 for node in group if _has_inner_list(node)) / n
    if inner >= 0.5:
        score *= 0.45

    if _in_boilerplate(group[0]):
        score *= 0.45
    return score


def top_groups(soup, limit: int = 5) -> list[tuple[float, Any, list]]:
    found: list[tuple[float, Any, list]] = []

    for parent in soup.find_all(True):
        if parent.name in SKIP_TAGS:
            continue
        children = [c for c in parent.children if getattr(c, "name", None)]
        if len(children) < 3:
            continue

        buckets: dict[tuple, list] = defaultdict(list)
        for child in children:
            if child.name in SKIP_TAGS:
                continue
            buckets[_sig(child)].append(child)

        for group in buckets.values():
            if len(group) < 3:
                continue
            score = _score_group(group)
            if score > 0.15:
                found.append((score, parent, group))

    found.sort(key=lambda item: item[0], reverse=True)
    return found[:limit]


# ---------------------------------------------------------------- 选择器


def _unique_selector(soup, node) -> str | None:
    for cls in _classes(node):
        candidate = f"{node.name}.{cls}"
        try:
            if len(soup.select(candidate)) == 1:
                return candidate
        except Exception:
            continue

    parts = []
    current = node
    while current is not None and getattr(current, "name", None) not in (None, "body", "html"):
        part = current.name
        classes = _classes(current)
        if classes:
            parts.append(part + "." + classes[0])
            break
        parent = current.parent
        if parent is not None:
            siblings = [s for s in parent.find_all(current.name, recursive=False)]
            if len(siblings) > 1:
                part += f":nth-of-type({siblings.index(current) + 1})"
        parts.append(part)
        current = current.parent

    return " ".join(reversed(parts)) if parts else None


def _items_selector(soup, parent, group: list) -> str | None:
    if parent is None or not group:
        return None
    parent_sel = _unique_selector(soup, parent)
    if not parent_sel:
        return None

    item = group[0]
    part = item.name
    classes = _classes(item)
    if classes:
        part += "." + classes[0]
    return f"{parent_sel} > {part}"


def _chain(item, node) -> list | None:
    """从 node 往上走到 item，返回 [item 的直接子节点, ..., node]。"""
    chain = []
    current = node
    while current is not None and current is not item:
        if getattr(current, "name", None) in (None, "html", "body"):
            return None
        chain.append(current)
        current = current.parent
    if current is not item:
        return None
    return list(reversed(chain))


def _matches(items: list, probe, node, selector: str) -> bool:
    """选择器要在 probe 上命中同一个节点，并且在多数条目上「取到的是同类东西」。

    只判断「取到了没有」不够。比如 `a` 在 probe 上正好是标题链接，
    在别的条目上却是第一个「国内」「国际」这类栏目标签——每个都取到了，
    但取到的根本不是同一列。
    """
    try:
        hit = probe.select_one(selector)
    except Exception:
        return False
    if hit is None or _text(hit) != _text(node):
        return False

    base = len(_text(node))
    matched = 0
    for item in items:
        try:
            candidate = item.select_one(selector)
        except Exception:
            return False
        if candidate is None:
            continue
        if base >= 4:
            size = len(_text(candidate))
            if size < base * 0.3 or size > base * 3.5:
                continue  # 长度差太多，多半是另一列
        matched += 1
    return matched / len(items) >= 0.7


def stable_selector(items: list, probe, node) -> str | None:
    """按「短 → 长」的顺序试候选，取第一个能稳定命中的。"""
    chain = _chain(probe, node)
    if not chain:
        return None

    candidates: list[str] = []
    tail = chain[-1]
    classes = _classes(tail)

    for cls in classes:
        candidates.append(f"{tail.name}.{cls}")
    if len(classes) >= 2:
        candidates.append(f"{tail.name}.{'.'.join(classes[:2])}")

    # 祖先 class + 自身
    for depth in range(2, len(chain) + 1):
        body = chain[-depth:]
        parts = []
        for element in body:
            element_classes = _classes(element)
            parts.append(element.name + ("." + element_classes[0] if element_classes else ""))
        candidates.append(" ".join(parts))

    # 最后兜底：带 nth-of-type 的完整路径
    parts = []
    for element in chain:
        part = element.name
        element_classes = _classes(element)
        if element_classes:
            part += "." + element_classes[0]
        else:
            parent = element.parent
            if parent is not None:
                siblings = [s for s in parent.find_all(element.name, recursive=False)]
                if len(siblings) > 1:
                    part += f":nth-of-type({siblings.index(element) + 1})"
        parts.append(part)
    candidates.append(" ".join(parts))

    for candidate in candidates:
        if _matches(items, probe, node, candidate):
            return candidate
    return None


# ---------------------------------------------------------------- 字段


def _pick_title_node(item):
    scored: list[tuple[float, Any]] = []

    for tag in item.find_all(["h1", "h2", "h3", "h4", "h5", "h6"]):
        scored.append((len(_text(tag)) + 8, tag))
    for anchor in item.find_all("a"):
        scored.append((len(_text(anchor)), anchor))
    for node in item.find_all(True):
        marker = " ".join(_classes(node)).lower()
        if any(word in marker for word in ("title", "name", "head", "subject")):
            scored.append((len(_text(node)) + 4, node))

    scored = [(score, node) for score, node in scored if len(_text(node)) >= 4]
    if not scored:
        return None
    return max(scored, key=lambda pair: pair[0])[1]


def _leaf_with(item, pattern: re.Pattern, max_len: int):
    for node in item.find_all(True):
        if node.find(True):
            continue
        value = _text(node)
        if value and len(value) <= max_len and pattern.search(value):
            return node
    return None


def _pick_image_node(item):
    best = None
    best_score = -1

    for img in item.find_all("img"):
        attr = next((a for a in ("src", "data-src", "data-original", "data-lazy-src") if img.get(a)), None)
        if not attr:
            continue

        marker = " ".join(_classes(img) + _classes(img.parent) if img.parent else _classes(img)).lower()
        score = 0
        if any(hint in marker for hint in GOOD_IMAGE_HINTS):
            score += 3
        if any(hint in marker for hint in BAD_IMAGE_HINTS):
            score -= 5

        for dimension in ("width", "height"):
            try:
                if int(img.get(dimension) or 0) >= 100:
                    score += 1
            except (TypeError, ValueError):
                pass

        if score > best_score:
            best_score, best = score, (img, attr)

    if best and best_score >= -2:
        return best
    return (None, None)


def _pick_summary_node(item, title_node):
    best = None
    best_len = 0
    for node in item.find_all(True):
        if node.find(True):
            continue
        if node is title_node:
            continue
        value = _text(node)
        if len(value) < 20:
            continue
        if title_node is not None and value in _text(title_node):
            continue
        if len(value) > best_len:
            best_len, best = len(value), node
    return best


def _probe_item(items: list):
    """取文本长度居中的那条，避免第一条带图片或置顶样式导致误判。"""
    ordered = sorted(items, key=lambda node: len(_text(node)))
    return ordered[len(ordered) // 2]


# ---------------------------------------------------------------- 主流程


def _build(soup, score: float, parent, group: list, url: str) -> dict:
    items_sel = _items_selector(soup, parent, group)
    if not items_sel:
        return {"ok": False, "reason": "找到了列表，但没法写成稳定的选择器", "score": score}

    probe = _probe_item(group)
    fields: dict[str, dict] = {}

    def register(name: str, node, attr: str, absolute: bool = False):
        if node is None:
            return
        selector = stable_selector(group, probe, node)
        if not selector:
            return
        spec = {"sel": selector, "attr": attr}
        if absolute:
            spec["absolute"] = True
        fields[name] = spec

    title_node = _pick_title_node(probe)
    register("标题", title_node, "text")

    link_node = None
    if title_node is not None:
        link_node = title_node if title_node.name == "a" else title_node.find_parent("a")
    if link_node is None or not link_node.get("href"):
        anchors = [a for a in probe.find_all("a", href=True) if len(_text(a)) >= 4]
        link_node = max(anchors, key=lambda a: len(_text(a))) if anchors else None
    if link_node is not None and link_node.get("href"):
        register("链接", link_node, "href", absolute=True)

    register("时间", _leaf_with(probe, DATE_RE, 40), "text")
    register("价格", _leaf_with(probe, PRICE_RE, 30), "text")

    image_node, image_attr = _pick_image_node(probe)
    if image_node is not None:
        register("图片", image_node, image_attr, absolute=True)

    summary_node = _pick_summary_node(probe, title_node)
    if summary_node is not None:
        selector = stable_selector(group, probe, summary_node)
        if selector and fields.get("标题", {}).get("sel") == selector:
            selector = None
        if selector:
            fields["摘要"] = {"sel": selector, "attr": "text"}

    if "标题" not in fields and "链接" not in fields:
        return {
            "ok": False,
            "reason": "识别到了列表，但没法确定哪一列是标题，这个页面可能是卡片式图文混排",
            "score": round(score, 3),
            "items_selector": items_sel,
        }

    ordered = {name: fields[name] for name in FIELD_ORDER if name in fields}
    return {
        "ok": True,
        "score": round(score, 3),
        "items_selector": items_sel,
        "fields": ordered,
        "count": len(group),
        "config": {
            "name": _guess_name(soup, url),
            "source": {"type": "html", "url": url, "items": items_sel, "base_url": url},
            "key": "链接" if "链接" in ordered else "标题",
            "fields": ordered,
        },
    }


def _quality(config: dict, soup, sample: int = 12) -> tuple[float, int]:
    """真的抽几条出来看看有没有值——比任何启发式分数都靠谱。

    返回 (标题非空率, 总行数)。只认「标题」这一列：只填上了链接不算数，
    广告位、导航条也全都有链接。
    """
    from .adapter import Adapter

    try:
        adapter = Adapter(config)
        nodes = soup.select(adapter.items_expr)
    except Exception:
        return 0.0, 0

    if not nodes:
        return 0.0, 0

    filled = 0
    for node in nodes[:sample]:
        if adapter.map_item(node).get("标题"):
            filled += 1
    return filled / min(len(nodes), sample), len(nodes)


def _rank(quality: float, rows: int) -> float:
    """综合评分：既要填得满，也要条数够多。

    之前的写法把条数封顶在 30，结果「110 条、标题填满 92%」输给了
    「30 条的侧栏、标题填满 100%」。条数本身是极强的信号——正文列表
    动辄几十上百条，侧栏榜单通常不超过 10 条，不该被质量差 0.08 抹平。
    """
    count_factor = 0.6 + 0.4 * min(rows, 60) / 60
    return quality * count_factor


def discover(html: str, url: str, debug: bool = False) -> dict:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup(["script", "style", "noscript", "template"]):
        tag.decompose()

    candidates = top_groups(soup, limit=4)
    if not candidates:
        return {"ok": False, "reason": "没有在页面里找到重复结构，可能整页都是脚本渲染", "score": 0.0}

    attempts = []
    for score, parent, group in candidates:
        result = _build(soup, score, parent, group, url)
        if result.get("ok"):
            quality, rows = _quality(result["config"], soup)
            result["quality"] = round(quality, 3)
            result["rows_total"] = rows
            result["rank"] = round(_rank(quality, rows), 3)
        attempts.append(result)

    usable = [item for item in attempts if item.get("ok")]
    if not usable:
        first = attempts[0]
        if debug:
            first["candidates"] = _candidate_summary(candidates)
        return first

    usable.sort(key=lambda item: (item["rank"], item["score"]), reverse=True)
    best = usable[0]

    if best["quality"] < 0.5:
        best = {
            "ok": False,
            "reason": "找到了几个候选列表，但抽出来的标题大多是空的，这个页面可能不适合直接列表化",
            "score": best["score"],
            "items_selector": best["items_selector"],
        }

    if debug:
        best["candidates"] = _candidate_summary(candidates)
        best["attempts"] = [
            {
                "score": item["score"],
                "quality": item.get("quality"),
                "rows": item.get("rows_total"),
                "rank": item.get("rank"),
                "selector": item.get("items_selector"),
            }
            for item in attempts
        ]
    return best


def _candidate_summary(candidates) -> list[dict]:
    return [
        {"score": round(score, 3), "parent": parent.name, "count": len(group), "sample": _text(group[0])[:40]}
        for score, parent, group in candidates
    ]


def _guess_name(soup, url: str) -> str:
    if soup.title and _text(soup.title):
        return _text(soup.title)[:40]
    return url[:60]


def _normalize_label(text: str) -> str:
    return re.sub(r"[\s>›»→←«<…·]+", "", text or "").lower()


def _numeric_next(soup, base_url: str) -> str | None:
    """数字分页：`<div class="pagebox"><span>1</span><a>2</a><a>3</a>…`

    当前页通常不是链接（span / strong），或者是带 active 类的那个。
    找到当前页 N，取数字为 N+1 的链接。
    """
    from urllib.parse import urljoin

    for container in soup.find_all(["div", "ul", "p", "nav"]):
        kids = [
            c for c in container.children
            if getattr(c, "name", None) in ("a", "span", "strong", "em", "b", "i", "li")
        ]
        if len(kids) < 3:
            continue

        # <li> 里再套 <a> 的写法很常见，展开一层
        flat = []
        for kid in kids:
            if kid.name == "li":
                inner = kid.find(["a", "span"])
                if inner is not None:
                    flat.append(inner)
            else:
                flat.append(kid)

        numbers = []
        for item in flat:
            label = item.get_text(strip=True)
            if not re.fullmatch(r"\d{1,3}", label):
                numbers = []
                break
            numbers.append((int(label), item))
        if len(numbers) < 3:
            continue

        marker = " ".join([container.get("id") or ""] + (container.get("class") or [])).lower()
        consecutive = all(numbers[i + 1][0] == numbers[i][0] + 1 for i in range(len(numbers) - 1))
        if "page" not in marker and "pager" not in marker and not consecutive:
            continue

        current = None
        for number, item in numbers:
            if item.name != "a":
                current = number
                break
        if current is None:
            for number, item in numbers:
                classes = " ".join(item.get("class") or []).lower()
                if any(word in classes for word in ("on", "active", "cur", "current", "sel")):
                    current = number
                    break

        if current is None:
            continue

        for number, item in numbers:
            if number == current + 1 and item.name == "a" and item.get("href"):
                href = urljoin(base_url, item["href"])
                if href.startswith("http") and href.rstrip("/") != base_url.rstrip("/"):
                    return href

    return None


def next_page_url(html: str, base_url: str) -> str | None:
    """找「下一页」链接。

    宁可漏判也不要误判——跳错页会让用户拿到一堆不相干的数据。
    所以文本匹配限定在 24 字以内，且只认明确的翻页词。
    """
    from urllib.parse import urljoin

    soup = BeautifulSoup(html, "lxml")

    # 1. <head> 里的 <link rel="next">，标准做法，最可靠
    for link in soup.find_all("link", href=True):
        rel = " ".join(link.get("rel") or []).lower()
        if "next" in rel:
            href = urljoin(base_url, link["href"])
            if href.startswith("http") and href.rstrip("/") != base_url.rstrip("/"):
                return href

    # 2. 正文里的「下一页」链接
    for anchor in soup.find_all("a", href=True):
        raw = anchor.get_text(" ", strip=True)
        if len(raw) > 24:
            continue

        text = _normalize_label(raw)
        rel = " ".join(anchor.get("rel") or []).lower()
        marker = " ".join(anchor.get("class") or []).lower()
        aria = (anchor.get("aria-label") or "").lower()

        hit = (
            rel == "next"
            or any(word in text for word in ("下一页", "下一頁", "下页", "next", "older"))
            or "next" in marker
            or "下一页" in aria
            or "next" in aria
        )
        if not hit:
            continue

        href = urljoin(base_url, anchor["href"])
        if href.startswith("http") and href.rstrip("/") != base_url.rstrip("/"):
            return href

    # 3. 数字分页
    return _numeric_next(soup, base_url)
