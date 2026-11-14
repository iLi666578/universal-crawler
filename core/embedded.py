"""从 HTML 内嵌的 JSON 里认列表。

为什么需要它：越来越多站点（京东热卖、部分商家页、各类 SSR 前端）把首屏数据
直接写进 `<script>var configs = {...}</script>`，页面上一条商品 DOM 都没有。
只认 DOM 的识别器在这种页面上会抓到页脚、导航这类「重复结构」，然后报成功——
用户拿到的是一行「常见问题」，还以为是自己输错了网址。

这里补上另一半：把 <script> 里的 JSON 切出来，找「像记录列表」的数组，
再按标题/价格/链接/图片/店铺/时间/编号把列映射出来。

选择器（CSS）在这里没有用武之地，所以返回的是**已经抽好的行**，不是查找规则。
"""

from __future__ import annotations

import html as _html
import json
import re
from datetime import datetime
from typing import Any
from urllib.parse import urljoin, urlparse

MAX_BLOB = 6 * 1024 * 1024
MIN_RECORDS = 3
MAX_RECORDS = 5000
MAX_DEPTH = 9

_SCRIPT = re.compile(r"<script(?![^>]*\bsrc\s*=)[^>]*>(.*?)</script>", re.I | re.S)
_ASSIGN = re.compile(r"=\s*([\{\[])")
_TRAILING_COMMA = re.compile(r",\s*([\]\}])")

# 站点图片 CDN 基址。JSON 里给的是 `jfs/t1/xxx.jpg` 这种站内相对路径，
# 不补前缀的话「图片」列全是下不动的半截地址，图片下载会把整列都算失败。
IMAGE_BASES = (
    ("jd.com", "https://img14.360buyimg.com/n0/"),
)

# 每组的别名按「越靠前越可信」排。`id` 放最后，免得抢在 skuId / goodsId 前面。
FIELD_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("标题", ("title", "goodsname", "skuname", "itemname", "productname", "warename",
              "subject", "headline", "name", "gname", "wordname")),
    ("价格", ("price", "saleprice", "jdprice", "currentprice", "promoprice", "finalprice",
              "pricestr", "lowestprice", "minprice", "skuprice", "pricevalue", "pricetext")),
    ("链接", ("landurl", "detailurl", "producturl", "itemurl", "wareurl", "jumpurl",
              "clickurl", "url", "link", "href")),
    ("图片", ("imageurl", "imgurl", "mainimage", "spuimage", "smallimage", "picurl",
              "image", "images", "cover", "thumbnail", "thumbnails", "pictures",
              "photos", "img", "pic")),
    ("店铺", ("shopname", "storename", "sellername", "vender", "vendor", "store", "shop")),
    ("作者", ("author", "username", "displayname", "nickname", "writername",
              "provider", "source", "user")),
    ("时间", ("onshelvestime", "publishtime", "pubtime", "createtime", "createdat",
              "updatetime", "updatedat", "publishedat", "publisheddatetime",
              "adddate", "addtime", "timestamp", "date", "time")),
    ("编号", ("skuid", "goodsid", "productid", "itemid", "wareid", "id", "spuid")),
    ("摘要", ("desc", "description", "summary", "abstract", "intro", "brief",
              "excerpt", "contenthtml", "content", "body", "text", "remark",
              "note", "comment")),
)

COLUMN_ORDER = ("标题", "作者", "价格", "店铺", "编号", "时间", "摘要", "链接", "图片")

_MONEY = re.compile(r"\d+(?:\.\d+)?")
_EPOCH = re.compile(r"^\d{10,13}$")
_ISO = re.compile(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}")
_DATEISH = re.compile(r"20\d{2}[-/年]\d{1,2}[-/月]\d{1,2}")
_TITLE_MIN = 4


# ---------------------------------------------------------------- 切 JSON


def _norm(key: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(key).lower())


def _balanced(text: str, start: int) -> str | None:
    """从 start 处的 `{` / `[` 开始，按配平切出一个完整片段。

    JS 里的字符串可能有转义引号，所以引号状态要单独跟踪；
    JSON 本身没有单引号，但切的是 <script> 里的 JS，不能假设。
    """
    if start >= len(text) or text[start] not in "{[":
        return None
    depth = 0
    quote = ""
    escaped = False
    for index in range(start, len(text)):
        char = text[index]
        if quote:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                quote = ""
            continue
        if char in "\"'":
            quote = char
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return text[start : index + 1]
    return None


def _loads(fragment: str) -> Any:
    try:
        return json.loads(fragment)
    except ValueError:
        pass
    # 尾逗号在 JS 里合法、JSON 里不合法，清掉再试一次
    try:
        return json.loads(_TRAILING_COMMA.sub(r"\1", fragment))
    except ValueError:
        return None


def _fragments(script: str) -> list[str]:
    out: list[str] = []
    for match in _ASSIGN.finditer(script):
        piece = _balanced(script, match.start(1))
        if piece and len(piece) > 80:
            out.append(piece)
    stripped = script.strip()
    if stripped[:1] in "{[":
        piece = _balanced(stripped, 0)
        if piece and len(piece) > 80:
            out.append(piece)
    return out


def _scripts(html: str) -> list[str]:
    return [m.group(1) for m in _SCRIPT.finditer(html) if len(m.group(1)) <= MAX_BLOB]


def _walk(obj: Any, path: str, out: list, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            _walk(value, f"{path}.{key}" if path else str(key), out, depth + 1)
    elif isinstance(obj, list):
        if MIN_RECORDS <= len(obj) <= MAX_RECORDS and all(isinstance(x, dict) for x in obj[:5]):
            out.append((path, obj))
        # 只往下走前 60 个，避免在大数组上把时间耗光
        for index, value in enumerate(obj[:60]):
            _walk(value, f"{path}[{index}]", out, depth + 1)


# ---------------------------------------------------------------- 认字段


def _plausible(field: str, value: Any) -> bool:
    if value is None or isinstance(value, (dict, list, bool)):
        return False
    text = str(value).strip()
    if not text:
        return False
    if field == "标题":
        return len(text) >= _TITLE_MIN
    if field == "价格":
        return _MONEY.fullmatch(text) is not None or _MONEY.fullmatch(text.replace("¥", "").replace("￥", "")) is not None
    if field == "链接":
        return text.startswith(("http://", "https://", "//", "/")) or ".html" in text
    if field == "图片":
        return ("/" in text or text.startswith("http")) and " " not in text and len(text) > 6
    if field == "时间":
        return bool(_EPOCH.match(text)) or bool(_DATEISH.search(text))
    return True


def _fill(items: list[dict], key: str, field: str) -> float:
    hits = sum(1 for item in items if _plausible(field, item.get(key)))
    return hits / len(items)


def _map_fields(items: list[dict]) -> dict[str, str]:
    keys: list[str] = []
    for item in items[:8]:
        for key in item:
            if key not in keys:
                keys.append(key)
    normalized = {key: _norm(key) for key in keys}

    mapping: dict[str, str] = {}
    for field, aliases in FIELD_KEYS:
        # 别名顺序优先于对象里的键顺序：价格要认 price 而不是先碰到的别的键
        for alias in aliases:
            hit = next((key for key in keys if normalized[key] == alias), None)
            if hit is None:
                continue
            if _fill(items, hit, field) >= 0.6:
                mapping[field] = hit
            break
    return mapping


def _judge(path: str, items: list[dict]) -> dict | None:
    mapping = _map_fields(items)
    if "标题" not in mapping:
        return None

    title_rate = _fill(items, mapping["标题"], "标题")
    if title_rate < 0.6:
        return None

    score = (
        0.40 * title_rate
        + 0.18 * ("价格" in mapping)
        + 0.16 * ("链接" in mapping)
        + 0.10 * ("图片" in mapping)
        + 0.06 * ("店铺" in mapping)
        + 0.10 * min(len(items), 40) / 40
    )
    if score < 0.55:
        return None

    return {
        "path": path,
        "records": items,
        "mapping": mapping,
        "score": round(score, 3),
        "count": len(items),
    }


# ---------------------------------------------------------------- JSON:API

# Flarum（论坛）、Drupal、Ember 这类站把数据包成 JSON:API：每个资源是
# {"type","id","attributes":{...},"relationships":{...}}，被引用的对象单列在
# 顶层 `included` 里。所有字段都压在 attributes 下一层，`_walk` + `_map_fields`
# 直接看是认不出来的——标题、时间、正文一个都碰不到，只能判断成"没有数据"。
# 所以先摊平，再走同一套字段映射。

def _html_to_text(text: str) -> str:
    """`contentHtml` 这类字段：留文字，去标签。表格里塞 HTML 标签没法看。"""
    if "<" not in text:
        return text
    plain = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", _html.unescape(plain)).strip()


def _jsonapi_shape(payload: Any) -> bool:
    if not isinstance(payload, dict) or "data" not in payload:
        return False
    data = payload.get("data")
    if isinstance(data, dict):
        return "type" in data and ("attributes" in data or "relationships" in data)
    if isinstance(data, list) and data:
        return all(isinstance(x, dict) and "type" in x for x in data[:3])
    return False


def _flatten_resource(resource: dict, index: dict, depth: int = 0) -> dict:
    """把一条 JSON:API 资源摊平成普通 dict，并把 to-one 关联取成名字。"""
    flat: dict = {}
    for key, value in (resource.get("attributes") or {}).items():
        if isinstance(value, str) and (key.lower().endswith("html") or key == "content"):
            flat[key] = _html_to_text(value)
        else:
            flat[key] = value
    if resource.get("id") is not None:
        flat["id"] = resource["id"]

    for relation, spec in (resource.get("relationships") or {}).items():
        ref = (spec or {}).get("data")
        if not isinstance(ref, dict):
            continue
        target = index.get((ref.get("type"), ref.get("id")))
        if not target or depth >= 1:
            continue
        sub = _flatten_resource(target, index, depth + 1)
        flat[relation] = (
            sub.get("displayName") or sub.get("username") or sub.get("name")
            or sub.get("title") or sub.get("id")
        )
    return flat


# 这些类型是"谁写的 / 归在哪个分类"，不是"写了什么"。详情页挑子资源时要跳过。
_NOT_CONTENT = ("users", "groups", "tags")


def from_jsonapi(payload: Any) -> dict | None:
    """JSON:API 形态的接口返回 → 记录列表（内部接口/论坛/headless CMS）。

    两种形态：
    - `data` 是列表：列表页，直接按条取；
    - `data` 是单条、内容在 `included`：详情页（一个帖子 + 它的回复），
      取 included 里条数最多的那类当行，并把父级的标题补给每一行
      （论坛帖子自己没有标题，没有这一句就整列空白）。
    """
    if isinstance(payload, str):
        payload = _loads(payload)
    if not _jsonapi_shape(payload):
        return None

    included = [item for item in (payload.get("included") or []) if isinstance(item, dict)]
    index = {(item.get("type"), item.get("id")): item for item in included}
    data = payload["data"]
    parent = None

    if isinstance(data, list):
        resources = [item for item in data if isinstance(item, dict)]
    else:
        parent = data
        groups: dict[str, list] = {}
        for item in included:
            kind = item.get("type")
            if kind in _NOT_CONTENT:
                continue
            groups.setdefault(kind, []).append(item)
        if groups:
            resources = max(groups.values(), key=len)
        else:
            resources = [data]

    records = [_flatten_resource(resource, index) for resource in resources]
    if parent is not None:
        head = _flatten_resource(parent, index)
        for record in records:
            if not record.get("title") and head.get("title"):
                record["title"] = head["title"]
            if not record.get("url") and head.get("slug"):
                record["url"] = "/d/" + str(head["slug"])
            # 详情接口里的回复常常不带 author（作者挂在主贴那条关系上），
            # 缺什么就从父级补：至少首楼不会空着
            for key in ("user", "author"):
                if not record.get(key) and head.get(key):
                    record[key] = head[key]

    mapping = _map_fields(records)
    if "标题" not in mapping and "摘要" in mapping:
        # 论坛帖子本来就没标题：拿正文开头当标题，总比整列空白强
        mapping["标题"] = mapping["摘要"]
    if "标题" not in mapping:
        return None
    if _fill(records, mapping["标题"], "标题") < 0.6:
        return None

    return {
        "path": "jsonapi." + (resources[0].get("type") if resources else "data"),
        "records": records,
        "mapping": mapping,
        "score": 0.9,
        "count": len(records),
    }


# ---------------------------------------------------------------- 嵌套卡片

# 资讯流常把文章再包一层：`sections[].subSections[].cards[].subCards[]`。
# 外层 card 只有 type / subCards，没有标题，`_walk` 会把它当成"没有数据的数组"；
# 真正的文章在内层，而内层常常只有 1~2 条，够不到 MIN_RECORDS。
# 所以补一遍"拆容器、只留叶子记录"的扫描：容器多深都行，只要有标题和地址。

_LEAF_TITLE_KEYS = ("title", "headline", "name", "subject")
_LEAF_URL_KEYS = ("url", "link", "href", "id")
_LEAF_IMAGE_KEYS = ("images", "image", "pictures", "photos", "thumbnails")


def _is_leaf(item: dict) -> bool:
    has_title = any(isinstance(item.get(k), str) and item.get(k) for k in _LEAF_TITLE_KEYS)
    has_url = any(item.get(k) for k in _LEAF_URL_KEYS)
    return has_title and has_url


def _squash(item: dict) -> dict:
    """把 `images[0].url`、`provider.name` 这类嵌套值压平。

    只压一层：列表取第一个 url，字典取 name/title。再深的值本来也没法进表格。
    """
    out: dict = {}
    for key, value in item.items():
        if isinstance(value, (str, int, float, bool)):
            out[key] = value
        elif isinstance(value, list) and value and isinstance(value[0], dict):
            if key.lower() in _LEAF_IMAGE_KEYS:
                url = next((x.get("url") for x in value if isinstance(x, dict) and x.get("url")), None)
                if url:
                    out[key] = url
        elif isinstance(value, dict):
            name = value.get("name") or value.get("title") or value.get("displayName")
            if isinstance(name, str) and name:
                out[key] = name
    return out


def _leaves_of(items: list, depth: int = 0) -> list[dict]:
    """把一个列表里的所有"叶子记录"挖出来，按 id/url 去重。"""
    if depth > MAX_DEPTH:
        return []
    out: list[dict] = []
    seen: set = set()
    for item in items[:200]:
        if isinstance(item, dict):
            if _is_leaf(item):
                record = _squash(item)
                key = record.get("id") or record.get("url") or record.get("link") or record.get("title")
                if key in seen:
                    continue
                seen.add(key)
                out.append(record)
                continue
            for value in item.values():
                if isinstance(value, list):
                    out.extend(_leaves_of(value, depth + 1))
        elif isinstance(item, list):
            out.extend(_leaves_of(item, depth + 1))
    return out


def _walk_leaf_groups(obj: Any, path: str, out: list, depth: int = 0) -> None:
    if depth > MAX_DEPTH:
        return
    if isinstance(obj, dict):
        for key, value in obj.items():
            _walk_leaf_groups(value, f"{path}.{key}" if path else str(key), out, depth + 1)
    elif isinstance(obj, list):
        leaves = _leaves_of(obj)
        if MIN_RECORDS <= len(leaves) <= MAX_RECORDS:
            out.append((path, leaves))
        for index, value in enumerate(obj[:60]):
            _walk_leaf_groups(value, f"{path}[{index}]", out, depth + 1)


def pick(html: str) -> dict | None:
    """扫一遍页面里所有内嵌 JSON，返回最像「记录列表」的那一个。"""
    best: dict | None = None
    for script in _scripts(html):
        for fragment in _fragments(script):
            payload = _loads(fragment)
            if payload is None:
                continue
            found: list[tuple[str, list]] = []
            _walk(payload, "", found)
            for path, items in found:
                candidate = _judge(path, items)
                if candidate is None:
                    continue
                if best is None or candidate["score"] > best["score"]:
                    best = candidate
    return best


def from_payload(payload: Any) -> dict | None:
    """同一个识别逻辑，作用在接口返回的 JSON 上（翻页时用）。"""
    if isinstance(payload, str):
        payload = _loads(payload)
    if payload is None:
        return None

    special = from_jsonapi(payload)
    if special is not None:
        return special

    best: dict | None = None
    found: list[tuple[str, list]] = []
    _walk(payload, "", found)
    for path, items in found:
        candidate = _judge(path, items)
        if candidate is None:
            continue
        if best is None or candidate["score"] > best["score"]:
            best = candidate

    # 再扫一遍嵌套卡片。只在明显更多时才换，避免把正常的列表抢掉：
    # 京东那种一条商品一个对象的接口，两种扫法条数一样，不会换。
    groups: list[tuple[str, list]] = []
    _walk_leaf_groups(payload, "", groups)
    for path, items in groups:
        candidate = _judge(path, items)
        if candidate is None:
            continue
        if best is None or candidate["count"] > max(best["count"] + 2, best["count"] * 1.5):
            best = candidate
    return best


def pick_js(text: str) -> dict | None:
    """从一份 .js 数据文件里认列表。

    单页应用常把数据单独放成 `js/data.js`，内容是
    `// generated by ...\\nwindow.NAV_DATA = {...};`——外面裹着注释和赋值语句，
    里面其实是标准 JSON。首页 HTML 只有一个空壳时，这个文件就是真正的数据源。
    """
    for fragment in _fragments(text):
        payload = _loads(fragment)
        if payload is None:
            continue
        found = from_payload(payload)
        if found:
            return found

    stripped = text.lstrip()
    if stripped[:1] in "{[":
        payload = _loads(_balanced(stripped, 0) or "")
        if payload is not None:
            return from_payload(payload)
    return None


# ---------------------------------------------------------------- 出行


def _image_base(page_url: str) -> str:
    host = (urlparse(page_url).hostname or "").lower()
    for suffix, base in IMAGE_BASES:
        if host == suffix or host.endswith("." + suffix):
            return base
    return ""


def _as_datetime(value: Any) -> str:
    text = str(value).strip()
    if _EPOCH.match(text):
        number = float(text)
        if number > 1e11:  # 毫秒
            number /= 1000.0
        try:
            return datetime.fromtimestamp(number).strftime("%Y-%m-%d %H:%M:%S")
        except (OSError, ValueError, OverflowError):
            return text
    if _ISO.match(text):
        # 接口给的是 ISO 8601（常带 +00:00），转成本地时间，别原样丢进表格
        try:
            moment = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return text
        if moment.tzinfo is not None:
            moment = moment.astimezone()
        return moment.strftime("%Y-%m-%d %H:%M:%S")
    return text


def _clean(field: str, value: Any, page_url: str, image_base: str) -> str:
    if value is None or isinstance(value, (dict, list, bool)):
        return ""
    if field == "时间":
        return _as_datetime(value)

    text = str(value).strip()
    if not text:
        return ""
    if field == "价格":
        match = _MONEY.search(text.replace(",", ""))
        return match.group(0) if match else text
    if field == "链接":
        return urljoin(page_url, text) if text else ""
    if field == "图片":
        if text.startswith("//"):
            return "https:" + text
        if text.startswith(("http://", "https://")):
            return text
        return (image_base or "") + text.lstrip("/")
    return text


def columns_of(mapping: dict[str, str]) -> list[str]:
    return [name for name in COLUMN_ORDER if name in mapping]


def build_rows(records: list[dict], mapping: dict[str, str], page_url: str) -> list[dict]:
    columns = columns_of(mapping)
    base = _image_base(page_url)
    rows: list[dict] = []
    for record in records:
        row: dict[str, str] = {}
        for field in columns:
            row[field] = _clean(field, record.get(mapping[field]), page_url, base)
        rows.append(row)
    return rows


def rows_from_payload(payload: Any, page_url: str) -> list[dict]:
    found = from_payload(payload)
    if not found:
        return []
    return build_rows(found["records"], found["mapping"], page_url)
