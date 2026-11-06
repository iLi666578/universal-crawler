"""把 YAML 适配器翻译成「取数 → 取条目 → 映射字段」的动作。

适配器是整个产品的公开接口：社区贡献站点，贡献的就是一个 yaml。
所以这里的 schema 要足够小、足够直白，宁可少支持一个特性，也别把
配置写成编程语言。
"""

from __future__ import annotations

import json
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
        elif self.kind == "json":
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
        if out_type == "datetime" and isinstance(raw, str):
            return _parse_dt(raw, spec.get("format"))

        if spec.get("absolute") and isinstance(raw, str):
            raw = _absolute(raw, self.base_url)
        return raw


def _parse_dt(value: str, fmt: str | None) -> str:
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


def _absolute(url: str, base: str) -> str:
    """把页面里的相对地址补成绝对地址。

    不能自己 lstrip("/") 再拼——`/img/a.png` 是**站根**相对，
    拼到 `http://host/list` 上会变成 `http://host/list/img/a.png`，
    凭空多一层目录。urljoin 就是专门处理这个的，交给它。
    """
    if url.startswith("//"):
        return "https:" + url
    if url.startswith("http://") or url.startswith("https://"):
        return url
    if not base:
        return url
    return urljoin(base, url)
