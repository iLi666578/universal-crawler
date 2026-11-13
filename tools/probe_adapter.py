"""「存成适配器」的断言（不联网）。

把一次通用抓取固化成 yaml，下次直接按配置跑——这条链路上最容易出错的是
"存出来的 yaml 跑不起来"。这里钉住：

1. 内嵌 JSON 的字段（embedded）要转成 jsonpath 的 path，时间/链接/图片要带类型和绝对地址
2. 需要渲染的页面要记下 render: true，否则存下来的适配器直连只能拿到空壳
3. 适配器能认出 embedded / js 两种来源（用假响应喂，不联网）
4. 时间戳（秒 / 毫秒）能转成日期，普通时刻不会被误转
5. 删除适配器时文件名解析挡住路径穿越（`../`、绝对路径、`_` 模板）

    python tools/probe_adapter.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import embedded
from core.adapter import Adapter, _absolute, _parse_dt, resolve_adapter_file
from core.paths import ADAPTER_DIR
from core.discover import draft_from_config

PASSED = 0
FAILED: list[str] = []


class FakeResponse:
    """Adapter.iter_items 只用到 headers 和 content，不需要真 requests 响应。"""

    status_code = 200
    headers = {"Content-Type": "text/html;charset=utf-8"}

    def __init__(self, text: str) -> None:
        self.content = text.encode("utf-8")


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name} {detail}")


GOODS = [
    {"id": "100%d" % i, "title": "测试商品第 %d 号连衣裙" % i, "price": "%d.00" % (99 + i),
     "imageUrl": "jfs/t1/%d/x.jpg" % i, "shopName": "店铺%d" % i,
     "onShelvesTime": 1790824550000, "landUrl": "https://item.example.com/%d.html" % i}
    for i in range(5)
]

EMBEDDED_HTML = (
    "<html><body><script>var configs = "
    + '{"moduleInfo":[{"id":"goods","data":' + __import__("json").dumps(GOODS, ensure_ascii=False) + "}]}"
    + ";</script></body></html>"
)

JS_TEXT = (
    "// generated\nwindow.NAV_DATA = "
    + __import__("json").dumps(
        {"bookmarks": [
            {"id": "bm_%d" % i, "title": "书签第 %d 个站点" % i,
             "url": "https://site%d.example.com/" % i,
             "desc": "说明 %d" % i, "addDate": str(1791301850 + i)}
            for i in range(5)
        ]},
        ensure_ascii=False,
    )
    + ";\n"
)


def main() -> None:
    print("[1] 草稿：字段规则要能写成 yaml")
    found = embedded.pick(EMBEDDED_HTML)
    check("先能认出内嵌商品", found is not None and found["count"] == 5)
    if not found:
        return

    config = {
        "name": "示例商城",
        "source": {"type": "embedded", "url": "https://shop.example.com/list", "items": found["path"]},
        "key": "编号",
        "fields": {name: {"embedded": key} for name, key in found["mapping"].items()},
    }
    draft = draft_from_config(config, "http")
    check("来源类型保留 embedded", draft["kind"] == "embedded", draft["kind"])
    check("字段转成 jsonpath", draft["fields"]["标题"] == {"path": "title"}, str(draft["fields"].get("标题")))
    check("时间标成 datetime", draft["fields"]["时间"].get("type") == "datetime", str(draft["fields"].get("时间")))
    check("链接标成绝对地址", draft["fields"]["链接"].get("absolute") is True)
    check("图片标成绝对地址", draft["fields"]["图片"].get("absolute") is True)
    check("内嵌来源不需要 render", draft["render"] is False)
    html_config = {
        "name": "示例商城",
        "source": {"type": "html", "url": "https://shop.example.com/list",
                   "items": "div.row > div.col", "base_url": "https://shop.example.com/list"},
        "key": "标题",
        "fields": {"标题": {"sel": "span.title", "attr": "text"},
                   "链接": {"sel": "a", "attr": "href", "absolute": True}},
    }
    check("渲染出来的页面要标 render", draft_from_config(html_config, "browser")["render"] is True)
    check("直连的页面不用标 render", draft_from_config(html_config, "http")["render"] is False)

    print("[2] 适配器能读内嵌 JSON")
    adapter = Adapter({
        "name": "示例商城",
        "source": {"type": "embedded", "url": "https://re.jd.com/list",
                   "items": found["path"], "base_url": "https://re.jd.com/list"},
        "key": "编号",
        "fields": draft["fields"],
    })
    items = adapter.iter_items(FakeResponse(EMBEDDED_HTML))
    check("取到 5 条", len(items) == 5, str(len(items)))
    if items:
        row = adapter.map_item(items[0])
        check("标题抽到了", row["标题"].startswith("测试商品"), str(row.get("标题")))
        check("时间戳转成日期", str(row["时间"]).startswith("2026-"), str(row.get("时间")))
        check("图片补成绝对地址", str(row["图片"]).startswith("https://img14.360buyimg.com/"),
              str(row.get("图片")))

    print("[3] items 路径对不上就老实返回空")
    wrong = Adapter({
        "name": "示例商城",
        "source": {"type": "embedded", "url": "https://shop.example.com/list",
                   "items": "data.other"},
        "key": "编号",
        "fields": draft["fields"],
    })
    check("路径不匹配时返回 0 条", wrong.iter_items(FakeResponse(EMBEDDED_HTML)) == [])

    print("[4] 适配器能读数据脚本 js")
    js_adapter = Adapter({
        "name": "导航站",
        "source": {"type": "js", "url": "https://nav.example.com/js/data.js",
                   "items": "bookmarks", "base_url": "https://nav.example.com/"},
        "key": "编号",
        "fields": {"标题": {"path": "title"}, "链接": {"path": "url", "absolute": True},
                   "摘要": {"path": "desc"}, "时间": {"path": "addDate", "type": "datetime"}},
    })
    js_items = js_adapter.iter_items(FakeResponse(JS_TEXT))
    check("从 window.X = {...} 里取到 5 条", len(js_items) == 5, str(len(js_items)))
    if js_items:
        row = js_adapter.map_item(js_items[0])
        check("摘要带出来了", row["摘要"] == "说明 0", str(row.get("摘要")))
        check("addDate 转成日期", str(row["时间"]).startswith("2026-"), str(row.get("时间")))

    print("[5] 时间与地址的边界")
    check("秒级时间戳", _parse_dt("1791301850", None).startswith("2026-"))
    check("毫秒时间戳", _parse_dt("1791301850000", None).startswith("2026-"))
    check("普通时刻原样保留", _parse_dt("11:18", None) == "11:18")
    check("日期串被规范成完整时刻", _parse_dt("2026-11-08", None).startswith("2026-11-08"))
    check(
        "图片相对路径按 CDN 前缀补",
        _absolute("jfs/t1/a.jpg", "https://re.jd.com/x", "https://img14.360buyimg.com/n0/")
        == "https://img14.360buyimg.com/n0/jfs/t1/a.jpg",
    )
    check(
        "站根相对路径仍用 urljoin",
        _absolute("/img/a.jpg", "https://re.jd.com/x") == "https://re.jd.com/img/a.jpg",
    )
    check(
        "普通相对路径不会被当成图片",
        _absolute("jfs/page", "https://re.jd.com/x", "https://img14.360buyimg.com/n0/")
        == "https://re.jd.com/jfs/page",
    )

    print("[9] 删适配器只认 adapters 目录里的 yaml")
    good = resolve_adapter_file("re.jd.com.yaml")
    check(
        "正常文件名落在 adapters 目录",
        os.path.basename(good) == "re.jd.com.yaml" and os.path.dirname(good) == ADAPTER_DIR,
        good,
    )
    for bad in ("../api.py", "..\\api.py", "C:/x.yaml", "C:\\x.yaml",
                "sub/x.yaml", "_template.yaml", "notes.txt", "", "   "):
        try:
            resolve_adapter_file(bad)
            refused = False
        except ValueError:
            refused = True
        check(f"拒绝带路径/非 yaml 的名字 {bad!r}", refused)

    report()


def report() -> None:
    print()
    if FAILED:
        print(f"{PASSED} 项通过，{len(FAILED)} 项失败：")
        for name in FAILED:
            print("  -", name)
        raise SystemExit(1)
    print(f"全部 {PASSED} 项通过")


if __name__ == "__main__":
    main()
