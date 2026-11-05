"""极简 path 取值器。

只支持三类语法，够覆盖 95% 的接口：
    a.b.c            普通下钻
    a.b[0].c         数组下标
    a.b[*].c         数组展开（返回列表）

不引入 jsonpath-ng 是刻意的：依赖越少，`git clone` 后能跑起来的概率越高。
"""

from __future__ import annotations

import re

_BRACKET = re.compile(r"\[([^\]]*)\]")


def tokenize(path: str) -> list:
    if not path:
        return []
    tokens: list = []
    for chunk in path.split("."):
        if not chunk:
            continue
        name = _BRACKET.sub("", chunk)
        if name:
            tokens.append(name)
        for inner in _BRACKET.findall(chunk):
            inner = inner.strip().strip("'\"")
            if inner == "*":
                tokens.append("*")
            elif inner.lstrip("-").isdigit():
                tokens.append(int(inner))
            elif inner:
                tokens.append(inner)
    return tokens


def query_all(obj, path: str) -> list:
    """沿 path 展开，返回所有命中的值组成的列表。"""
    results = [obj]
    for token in tokenize(path):
        nxt: list = []
        for cur in results:
            if token == "*":
                if isinstance(cur, (list, tuple)):
                    nxt.extend(cur)
                elif isinstance(cur, dict):
                    nxt.extend(cur.values())
            elif isinstance(token, int):
                if isinstance(cur, (list, tuple)) and -len(cur) <= token < len(cur):
                    nxt.append(cur[token])
            elif isinstance(cur, dict):
                if token in cur:
                    nxt.append(cur[token])
            elif isinstance(cur, (list, tuple)) and token.isdigit():
                idx = int(token)
                if 0 <= idx < len(cur):
                    nxt.append(cur[idx])
        results = nxt
        if not results:
            break
    return results


def query_one(obj, path: str, default=None):
    values = query_all(obj, path)
    return values[0] if values else default
