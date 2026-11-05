"""落盘层：CSV 与 SQLite 去重。

CSV 一律带 BOM，不然 Windows 上双击打开是乱码——这种细节决定了别人
愿不愿意继续用你的工具。
"""

from __future__ import annotations

import csv
import os
import sqlite3
from typing import Iterable


class CsvSink:
    """CSV 输出。

    默认追加写：定时任务每天跑一次，数据要累积在同一张表里，
    而不是每次把昨天的结果覆盖掉。
    """

    def __init__(self, path: str, fieldnames: list[str], append: bool = True) -> None:
        self.path = path
        directory = os.path.dirname(os.path.abspath(path))
        os.makedirs(directory, exist_ok=True)

        exists = os.path.exists(path) and os.path.getsize(path) > 0
        if append and exists:
            with open(path, encoding="utf-8-sig") as fh:
                header = fh.readline().strip().split(",")
            if header != fieldnames:
                raise ValueError(
                    f"字段与已有文件不一致，拒绝追加写入 {path}\n"
                    f"  已有：{header}\n  当前：{fieldnames}\n"
                    f"  换个 --out，或者加 --overwrite"
                )
            # 已有内容带 BOM，追加时必须用不带 BOM 的编码，否则 BOM 会插到行中间
            self._fh = open(path, "a", encoding="utf-8", newline="")
            self.appended = True
        else:
            self._fh = open(path, "w", encoding="utf-8-sig", newline="")
            self.appended = False

        self._writer = csv.DictWriter(self._fh, fieldnames=fieldnames, extrasaction="ignore")
        if not self.appended:
            self._writer.writeheader()
        self.count = 0

    def write(self, row: dict) -> None:
        self._writer.writerow(row)
        self.count += 1

    def close(self) -> None:
        self._fh.close()

    def __enter__(self) -> "CsvSink":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class LazyCsvSink:
    """第一次真正写入时才创建文件。

    为什么要在意这个：去重全部命中时（新增 0 条），如果仍然按
    `append=False` 打开文件，那个站之前抓的数据会被清成只剩表头。
    "今天没有新数据"不该导致"昨天的数据没了"，所以文件得等到
    确实有行要写的时候再碰。
    """

    def __init__(self, path: str, fieldnames: list[str], append: bool = True) -> None:
        self.path = path
        self.fieldnames = fieldnames
        self.append = append
        self._real: CsvSink | None = None
        self.appended: bool | None = None
        self.count = 0

    def write(self, row: dict) -> None:
        if self._real is None:
            self._real = CsvSink(self.path, self.fieldnames, append=self.append)
            self.appended = self._real.appended
        self._real.write(row)
        self.count += 1

    def close(self) -> None:
        if self._real is not None:
            self._real.close()

    @property
    def created(self) -> bool:
        return self._real is not None

    def __enter__(self) -> "LazyCsvSink":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


class Dedupe:
    """跨运行去重：同一个 key 抓过就不再写。

    自用场景下这是刚需——每天的定时任务只该产出新数据。
    """

    def __init__(self, db_path: str, namespace: str = "default") -> None:
        directory = os.path.dirname(os.path.abspath(db_path))
        os.makedirs(directory, exist_ok=True)
        self.namespace = namespace
        self.conn = sqlite3.connect(db_path)
        self.conn.execute(
            "CREATE TABLE IF NOT EXISTS seen (ns TEXT, key TEXT, at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,"
            " PRIMARY KEY (ns, key))"
        )
        self.conn.commit()
        self.hits = 0

    def is_new(self, key) -> bool:
        """新 key 返回 True 并记下；见过返回 False。"""
        if key in (None, "", []):
            return True
        key = str(key)
        try:
            self.conn.execute(
                "INSERT INTO seen (ns, key) VALUES (?, ?)", (self.namespace, key)
            )
            self.conn.commit()
            return True
        except sqlite3.IntegrityError:
            self.hits += 1
            return False

    def close(self) -> None:
        self.conn.close()


def write_jsonl(path: str, rows: Iterable[dict]) -> int:
    import json

    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    n = 0
    with open(path, "w", encoding="utf-8") as fh:
        for row in rows:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            n += 1
    return n
