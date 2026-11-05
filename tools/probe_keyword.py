"""关键词定位自检。

    python tools/probe_keyword.py

纯 Python 断言，不启动服务、不联网。覆盖段落切分、命中规则、片段截断、
原文跳转链接、CSV 不夹带内部字段，以及 /api/jobs/{id}/rows 的关键词查询链路。

特意断言了「0 命中」场景：抓到 2 条但没有一条命中时，接口仍要返回
parsed_total=2，否则前端会把它显示成「抓取失败」——这个项目踩过这个坑。
"""

from __future__ import annotations

import csv
import os
import sys
import tempfile

# 直接 `python tools/probe_keyword.py` 时 sys.path[0] 是 tools/，够不着 core/
BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE not in sys.path:
    sys.path.insert(0, BASE)

from bs4 import BeautifulSoup

from core.keyword import (
    HIT_COLUMNS,
    annotate,
    fold,
    parse_keywords,
    public_row,
    split_paragraphs,
)
from core.storage import CsvSink

PASSED = 0


def ok(cond: bool, name: str) -> None:
    global PASSED
    if not cond:
        raise AssertionError(name)
    PASSED += 1
    print("  PASS  " + name)


HTML = """
<li class="news">
  <h3><a href="/a/1">新英雄遐思登场</a></h3>
  <p>第一段讲平衡性调整，和关键词无关。</p>
  <p>第二段提到新英雄的技能与皮肤，后面还有很长很长的内容用来验证片段会被
     合理地截断到关键词前后各四十个字，不至于把整段都塞进表格里。</p>
  <p>第三段再次出现新英雄，用来数命中次数。</p>
</li>
"""

node = BeautifulSoup(HTML, "lxml").find("li")
paras = split_paragraphs(node)
ok(len(paras) == 4, "标题 + 3 段正文切成 4 段")
ok(paras[0] == "新英雄遐思登场", "标题作为第 1 段")

row = {
    "标题": "新英雄遐思登场",
    "链接": "https://example.com/a/1",
    "_paragraphs": paras,
}

ok(parse_keywords("新英雄 皮肤，遐思、新英雄") == ["新英雄", "皮肤", "遐思"], "空格/逗号/顿号分隔并去重")
ok(parse_keywords("  ") == [], "空关键词返回空列表")
ok(fold("ＶＡＬＯＲＡＮＴ") == "valorant", "全角转半角 + 大小写折叠且长度不变")

info = annotate(row, ["皮肤"])
ok(info is not None, "命中单个关键词")
ok("皮肤" in info["命中片段"], "片段保留关键词原文")
ok(info["命中片段"].endswith("…"), "长段落后方被截断并标省略号")
ok(info["命中位置"] == "第 3 段", "命中位置指向第 3 段")
ok(info["原文"].startswith("https://example.com/a/1#:~:text="), "原文带 text fragment 定位")

title_hit = annotate(row, ["新英雄"])
ok("标题" in title_hit["命中位置"], "命中标题时标出证据字段")
ok(title_hit["命中次数"] == 3, "同一条目多处命中次数累加")

ok(annotate(row, ["完全不存在的词"]) is None, "无命中返回 None")
ok(annotate(row, ["新英雄", "完全不存在的词"], "all") is None, "AND 模式缺词即不命中")
ok(annotate(row, ["新英雄", "皮肤"], "all") is not None, "AND 模式全部命中才通过")
ok(annotate(row, ["皮肤", "不存在的词"], "any") is not None, "OR 模式任一命中即可")

mixed = {"_paragraphs": ["Valorant 新版本上线", "ＶＡＬＯＲＡＮＴ 全角写法"], "链接": ""}
ok(annotate(mixed, ["valorant"]) is not None, "英文大小写不敏感")
ok(annotate(mixed, ["VALORANT"]) is not None, "全角字母能命中半角关键词")

long_row = {"_paragraphs": ["甲" * 100 + "关键词" + "乙" * 100], "链接": ""}
snippet = annotate(long_row, ["关键词"])["命中片段"]
ok(len(snippet) <= 85 and "关键词" in snippet, "片段截到关键词前后各 40 字且不切掉词")

hashed = {"_paragraphs": ["关键词在这里"], "链接": "https://example.com/a#top"}
ok(annotate(hashed, ["关键词"])["原文"] == "https://example.com/a#top", "已有锚点时不叠加 text fragment")

fallback = {"标题": "皮肤上新", "摘要": "一段说明", "链接": "https://example.com/x"}
ok(annotate(fallback, ["皮肤"]) is not None, "适配器模式没有 DOM 节点时用字段兜底")
ok("_paragraphs" not in public_row(row), "下发前端前剥掉段落索引")

with tempfile.TemporaryDirectory() as tmp:
    path = os.path.join(tmp, "probe.csv")
    sink = CsvSink(path, ["标题", "链接"], append=False)
    sink.write(row)
    sink.close()
    with open(path, encoding="utf-8-sig", newline="") as fh:
        header = next(csv.reader(fh))
    ok(header == ["标题", "链接"], "CSV 不含 _paragraphs / 命中列")

# 直接调接口函数，验证关键词参数链路（import api 会做一次启动时的目录初始化）
import api  # noqa: E402

test_id = "probe-keyword"
api.JOBS[test_id] = {
    "id": test_id,
    "kind": "universal",
    "status": "done",
    "rows": [
        row,
        {"标题": "无关条目", "链接": "https://example.com/a/2", "_paragraphs": ["这里什么都没有"]},
    ],
    "parsed_rows": None,
    "result": {"columns": ["标题", "链接"]},
    "error": None,
}

plain = api.get_rows(test_id, limit=2000)
ok(plain["total"] == 2 and plain["hit_count"] is None, "无关键词时接口行为不变")
ok("_paragraphs" not in plain["rows"][0], "无关键词时也不下发内部字段")

hit = api.get_rows(test_id, limit=2000, keyword="皮肤")
ok(hit["parsed_total"] == 2 and hit["hit_count"] == 1, "命中数与抓到的总条数分开返回")
ok(hit["total"] == 2, "默认仍返回全量，不静默丢行")
ok(all(col in hit["columns"] for col in HIT_COLUMNS), "命中列追加到 columns")
ok("_paragraphs" not in hit["rows"][0], "命中行也不夹带内部字段")

only = api.get_rows(test_id, limit=2000, keyword="皮肤", only_hits=1)
ok(only["total"] == 1 and len(only["rows"]) == 1, "只看命中时只返回命中行")
ok(only["parsed_total"] == 2, "只看命中时仍保留原始总数")

none = api.get_rows(test_id, limit=2000, keyword="不存在的词", only_hits=1)
ok(
    none["hit_count"] == 0 and none["total"] == 0 and none["parsed_total"] == 2,
    "0 命中时仍能区分「抓到 2 条」与「抓取失败」",
)
ok(
    api.get_rows(test_id, limit=2000, keyword="皮肤 不存在的词", mode="all", only_hits=1)["hit_count"] == 0,
    "AND 模式缺词时 0 命中",
)

print("\n关键词断言全部通过（%d 项）" % PASSED)
