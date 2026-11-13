"""把 YAML 适配器翻译成「取数 → 取条目 → 映射字段」的动作。

适配器是整个产品的公开接口：社区贡献站点，贡献的就是一个 yaml。
所以这里的 schema 要足够小、足够直白，宁可少支持一个特性，也别把
配置写成编程语言。
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime
from typing import Any
from urllib.parse import urljoin

import yaml
from bs4 import BeautifulSoup

from .fetch import decode
from .jsonpath import query_all

_NUM = re.compile(r"-?\d+(?:\.\d+)?")


class _SoftDict(dict):
    """模板里缺字段时返回空串，而不是抛 KeyError。"""

    def __missing__(self, key):  # noqa: D105
        return ""


class Adapter:
    def __init__(self, cfg: dict, path: str = "") -> None:
        self.cfg = cfg
        self.path = path
        self.name = cfg.get("name") or "unnamed"
        source = cfg.get("source") or {}
        self.source = source
        self.kind = source.get("type", "html")
        self.url = source.get("url", "")
        self.params = dict(source.get("params") or {})
        self.headers = dict(source.get("headers") or {})
        self.pagination = source.get("pagination") or {}
        self.items_expr = source.get("items") or ""
        # 有些站点直连只能拿到空壳，适配器也得能要求"先渲染再说"
        self.render = bool(source.get("render"))
        self.fields: dict[str, dict] = cfg.get("fields") or {}
        self.key_field = cfg.get("key") or (next(iter(self.fields), None))
        self.base_url = source.get("base_url") or self._guess_base()

        if not self.url:
            raise ValueError("适配器缺少 source.url")
        if not self.items_expr:
            raise ValueError("适配器缺少 source.items")
        if not self.fields:
            raise ValueError("适配器缺少 fields")

    def _guess_base(self) -> str:
        match = re.match(r"^(https?://[^/]+)", self.url)
        return match.group(1) if match else ""

    @classmethod
    def load(cls, path: str) -> "Adapter":
        with open(path, encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        if not isinstance(cfg, dict):
            raise ValueError(f"{path} 不是一个合法的适配器（顶层应为映射）")
        return cls(cfg, path)

    # ---------- 翻页 ----------

    @property
    def page_param(self) -> str | None:
        return self.pagination.get("param")

    def page_params(self, index: int) -> dict:
        params = dict(self.params)
        if self.page_param:
            start = self.pagination.get("start", 1)
            step = self.pagination.get("step", 1)
            params[self.page_param] = start + index * step
        return params

    def page_url(self, index: int) -> str:
        template = self.pagination.get("url_template")
        if template:
            return template.format(page=index + 1, offset=index * int(self.pagination.get("step", 1)))
        return self.url

    # ---------- 取条目 ----------

    def iter_items(self, resp) -> list:
        text = decode(resp)
        if self.kind in ("embedded", "js"):
            # embedded：页面 HTML 里内嵌的 JSON；js：专门的数据脚本（js/data.js）
            from .embedded import pick, pick_js

            found = pick_js(text) if self.kind == "js" else pick(text)
            if not found:
                return []
            # yaml 里写了 items 路径时校验一下，路径对不上就说明站点换了结构，
            # 宁可返回空让上层报"没取到"，也别默默换成另一批数据。
            if self.items_expr and found["path"] and self.items_expr != found["path"]:
                hit = found["path"].endswith(self.items_expr) or found["path"] == self.items_expr
                if not hit:
                    return []
            return found["records"]
        if self.kind == "json":
            payload = json.loads(text)
            # `data.items` 命中的是列表本身，需要摊平一层
            flat: list = []
            for hit in query_all(payload, self.items_expr):
                flat.extend(hit if isinstance(hit, list) else [hit])
            return [v for v in flat if isinstance(v, dict)]
        soup = BeautifulSoup(text, "lxml")
        return soup.select(self.items_expr)

    # ---------- 字段映射 ----------

    def map_item(self, item: Any) -> dict:
        row: dict[str, Any] = {}
        ctx: dict[str, Any] = {}
        for name, spec in self.fields.items():
            value = self._value(item, spec, ctx)
            row[name] = value
            if value not in (None, ""):
                ctx[name] = value
        return row

    def _value(self, item: Any, spec: dict, ctx: dict) -> Any:
        if "template" in spec:
            raw = self._from_template(item, spec["template"], ctx)
        elif self.kind in ("json", "embedded", "js"):
            raw = self._from_json(item, spec)
        else:
            raw = self._from_html(item, spec)
        return self._cast(raw, spec)

    def _from_template(self, item: Any, template: str, ctx: dict) -> str | None:
        scope = {}
        if isinstance(item, dict):
            scope.update({k: v for k, v in item.items() if isinstance(v, (str, int, float))})
        scope.update({k: v for k, v in ctx.items() if isinstance(v, (str, int, float))})
        try:
            return template.format_map(_SoftDict(scope))
        except (ValueError, IndexError):
            return None

    def _from_json(self, item: dict, spec: dict) -> Any:
        values = query_all(item, spec.get("path", ""))
        if spec.get("type") == "list":
            return [v for v in values if v not in (None, "")]
        return values[0] if values else None

    def _from_html(self, item, spec: dict) -> Any:
        selector = spec.get("sel")
        node = item if not selector else item.select_one(selector)
        if node is None:
            return None
        attr = spec.get("attr", "text")
        if attr == "text":
            return node.get_text(" ", strip=True)
        if attr == "html":
            return str(node)
        return node.get(attr)

    def _cast(self, raw: Any, spec: dict) -> Any:
        if raw is None:
            return spec.get("default")
        out_type = spec.get("type", "str")

        if out_type == "list":
            items = raw if isinstance(raw, list) else [raw]
            cleaned = [str(x).strip() for x in items if str(x).strip()]
            return spec.get("sep", " / ").join(cleaned)
        if isinstance(raw, list):
            raw = raw[0] if raw else None
            if raw is None:
                return spec.get("default")

        if isinstance(raw, str):
            raw = raw.strip()

        if out_type in ("int", "float") and isinstance(raw, str):
            match = _NUM.search(raw.replace(",", ""))
            if not match:
                return spec.get("default")
            raw = match.group(0)
            return int(float(raw)) if out_type == "int" else float(raw)
        if out_type == "datetime":
            # 接口里的时间常是数字时间戳，不是字符串——直接 isinstance 判断会漏掉
            return _parse_dt(str(raw), spec.get("format"))

        if spec.get("absolute") and isinstance(raw, str):
            from .embedded import _image_base

            raw = _absolute(raw, self.base_url, _image_base(self.base_url))
        return raw


def _parse_dt(value: str, fmt: str | None) -> str:
    # 十位/十三位纯数字 = 秒级/毫秒级时间戳（书签站的 addDate、接口的 createTime 都是这样）
    text = str(value).strip()
    if not fmt and text.isdigit() and 10 <= len(text) <= 13:
        number = float(text)
        if number > 1e11:
            number /= 1000.0
        try:
            return datetime.fromtimestamp(number).isoformat(sep=" ")[:19]
        except (OSError, ValueError, OverflowError):
            return value
    if fmt:
        try:
            return datetime.strptime(value, fmt).isoformat(sep=" ")
        except ValueError:
            return value
    for candidate in ("%Y-%m-%d %H:%M:%S", "%Y/%m/%d %H:%M:%S", "%Y-%m-%d", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(value, candidate).isoformat(sep=" ")
        except ValueError:
            continue
    return value


_IMAGE_PATH = re.compile(r"^[\w./-]+\.(?:jpe?g|png|webp|gif|avif)$", re.I)


def _absolute(url: str, base: str, image_base: str = "") -> str:
    """把页面里的相对地址补成绝对地址。

    不能自己 lstrip("/") 再拼——`/img/a.png` 是**站根**相对，
    拼到 `http://host/list` 上会变成 `http://host/list/img/a.png`，
    凭空多一层目录。urljoin 就是专门处理这个的，交给它。

    例外是站点自己的图片 CDN：`jfs/t1/xxx.jpg` 这种既不是站根相对、也不是
    完整地址，urljoin 会拼成 `https://re.jd.com/jfs/...`（404）。这种要按
    站点登记过的 CDN 前缀补。
    """
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if image_base and not url.startswith("/") and _IMAGE_PATH.match(url):
        return image_base + url.lstrip("/")
    if not base:
        return url
    return urljoin(base, url)


def resolve_adapter_file(filename: str, folder: str | None = None) -> str:
    """把用户给的文件名解析成适配器目录里的路径，挡住路径穿越。

    删除适配器是直接删磁盘文件，不能只信前端传什么。只接受
    `adapters/` 下的 `*.yaml` 文件名：带目录的（`../api.py`、`C:////x.yaml`、
    `sub/x.yaml`）、`_` 开头的模板、别的扩展名，一律拒绝。

    用 `basename(name) != name` 一次挡掉所有带目录的写法，比逐个过滤
    `..`、`/`、`\\` 更省事，也不容易漏。
    """
    from .paths import ADAPTER_DIR

    name = (filename or "").strip()
    if not name or name != os.path.basename(name) or name.startswith("_"):
        raise ValueError("适配器文件名不合法")
    if not name.lower().endswith(".yaml"):
        raise ValueError("只接受 .yaml 适配器文件")
    return os.path.join(folder or ADAPTER_DIR, name)
