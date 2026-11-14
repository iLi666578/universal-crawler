"""内嵌 JSON 识别的断言集（不联网）。

京东热卖（re.jd.com/search?keyword=手机）这类页面有个共同的坑：
首屏商品全在 `<script>var configs = {...}</script>` 里，页面上一条商品 DOM 都没有。
只认 DOM 的识别器会抓到页脚的 5 条导航链接，然后报"识别成功"——
用户看到表格里只有一行"常见问题"。

这个脚本把那种页面压成一个本地 fixture，钉住四件事：

1. 能从内嵌 JSON 里认出商品数组，并映射出标题/价格/链接/图片/店铺/时间/编号
2. 价格、相对图片路径、毫秒时间戳都被整理成能直接进表格的值
3. 广告位、筛选词这类"非记录数组"不会被选中
4. 页面上同时有页脚导航时，discover 走内嵌 JSON，不会把「常见问题」当数据

    python tools/probe_embedded.py
"""

from __future__ import annotations

import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import embedded
from bs4 import BeautifulSoup

from core import platforms, universal
from core.adapter import Adapter
from core.discover import discover

PASSED = 0
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name} {detail}")


GOODS = [
    {
        "id": "100320690689",
        "title": "HUAWEI Mate 90 【24期免息】12GB+256GB 零度白 麒麟9030 华为手机",
        "imageUrl": "jfs/t1/546500/10/7636/92405/6ad89480F8c96d345/00835a05a0f808b0.jpg",
        "price": "5999.00",
        "shopName": "华为京东自营旗舰店",
        "onShelvesTime": 1790824550000,
        "landUrl": "https://item.jd.com/100320690689.html",
    },
    {
        "id": "100320716471",
        "title": "HUAWEI Mate 90 Pro Max 【24期免息】12GB+512GB 曜石黑 华为手机",
        "imageUrl": "jfs/t1/562406/26/3282/99552/6ae5b5d5F2d706e6a/00835a05a0bcb386.jpg",
        "price": "9498.00",
        "shopName": "华为京东自营旗舰店",
        "onShelvesTime": 1790824550000,
        "landUrl": "https://item.jd.com/100320716471.html",
    },
    {
        "id": "100415672818",
        "title": "小米Xiaomi 18 Pro 妙享背屏 2nm第六代骁龙8至尊 徕卡双2亿 白色 5G手机",
        "imageUrl": "jfs/t1/518744/1/15254/44172/6ab3b2aaF5620b4f7/008332032049a14f.jpg",
        "price": "5999.00",
        "shopName": "小米京东自营旗舰店",
        "onShelvesTime": 1790824550000,
        "landUrl": "https://item.jd.com/100415672818.html",
    },
    {
        "id": "100318040283",
        "title": "一加 16 16GB+512GB 明日星光 第六代骁龙 8 5G智能游戏电竞旗舰手机",
        "imageUrl": "jfs/t1/545332/22/1623/134214/6acb2263F2a83a6ca/00837d07d0d2e2a9.jpg",
        "price": "7499.00",
        "shopName": "一加手机京东自营旗舰店",
        "onShelvesTime": 1790824550000,
        "landUrl": "https://item.jd.com/100318040283.html",
    },
    {
        "id": "10234777190229",
        "title": "OPPOFind X10 旗舰手机 哈苏超清原相机 双2亿镜头群 12GB+256GB 浅钛",
        "imageUrl": "jfs/t1/550656/8/6607/83074/6ae06e41Fadea3807/00833203204ddcbb.jpg",
        "price": "5499.00",
        "shopName": "OPPO全场景旗舰店",
        "onShelvesTime": 1790824550000,
        "landUrl": "https://item.jd.com/10234777190229.html",
    },
]

CONFIGS = {
    "title": "手机 - 商品搜索 - 京东热卖",
    "keyword": "手机",
    "summary": {"total": 7680, "pagecount": 160, "page": 1},
    "moduleInfo": [
        {
            "sn": 58731,
            "id": "nav-pc-search-upgrade",
            "data": {
                # 广告位：有标题、有图，但没有价格/链接，最容易骗过"看标题"的识别
                "banners": [
                    {"query": "家用电器", "imgUrl": "//cdn.example.com/b1.png",
                     "titleTop": "品质家电焕新生活", "subTitle": "智能科技一步到位"},
                    {"query": "面部护肤", "imgUrl": "//cdn.example.com/b2.png",
                     "titleTop": "宠爱自己呵护肌肤", "subTitle": "臻选大牌口碑之选"},
                    {"query": "电脑", "imgUrl": "//cdn.example.com/b3.png",
                     "titleTop": "爆款电脑性能拉满", "subTitle": "高效办公畅快娱乐"},
                ],
            },
        },
        {"sn": 58732, "id": "goods-pc-filter-upgrade", "data": GOODS},
    ],
}

# 页脚那 5 条导航就是这个坑的源头：结构重复、有链接、文字够长
FOOTER = "".join(
    f'<dl class="fore1"><dt>{name}</dt>'
    f'<dd><a href="https://help.jd.com/{slug}.html">{name}帮助</a></dd></dl>'
    for name, slug in [
        ("购物指南", "guide"), ("配送方式", "delivery"), ("支付方式", "pay"),
        ("售后服务", "service"), ("特色服务", "feature"),
    ]
)

HTML = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="UTF-8"><title>京东热卖</title></head>
<body>
<div class="wrap">{FOOTER}</div>
<script> var configs = {json.dumps(CONFIGS, ensure_ascii=False)}; </script>
<script> var tracker = {{"a": 1,}}; </script>
</body>
</html>
"""

PAGE_URL = "https://re.jd.com/search?keyword=%E6%89%8B%E6%9C%BA"


def rows_of(result: dict, html: str) -> list[dict]:
    adapter = Adapter(result["config"])
    return [adapter.map_item(node) for node in BeautifulSoup(html, "lxml").select(adapter.items_expr)]


def main() -> None:
    print("[1] 内嵌 JSON 识别")
    found = embedded.pick(HTML)
    check("认出了商品数组", found is not None)
    if not found:
        report()
        return

    check("条数正确", found["count"] == len(GOODS), f'got {found["count"]}')
    check("路径指向商品模块", found["path"] == "moduleInfo[1].data", found["path"])
    check("评分达到满分线", found["score"] >= 0.9, str(found["score"]))

    mapping = found["mapping"]
    for field in ("标题", "价格", "链接", "图片", "店铺", "时间", "编号"):
        check(f"映射出「{field}」", field in mapping, str(mapping))
    check("广告位没被选中", mapping.get("标题") == "title", str(mapping.get("标题")))

    print("[2] 值整理")
    rows = embedded.build_rows(found["records"], mapping, PAGE_URL)
    first = rows[0]
    check("价格保留两位小数", first["价格"] == "5999.00", first["价格"])
    check("链接是绝对地址", first["链接"].startswith("https://item.jd.com/"), first["链接"])
    check(
        "图片补上了 CDN 前缀",
        first["图片"].startswith("https://img14.360buyimg.com/n0/jfs/"),
        first["图片"],
    )
    check("毫秒时间戳转成日期", first["时间"].startswith("2026-"), first["时间"])
    check("编号用的是 sku 而不是 spu", first["编号"] == "100320690689", first["编号"])
    check(
        "图片列能被图片下载识别（值以 http 开头）",
        all(row["图片"].startswith("http") for row in rows),
    )

    print("[3] 接口响应也能认（翻页用同一条路）")
    payload = json.dumps({"code": 200, "data": {"products": GOODS, "totalPages": 160}})
    from_payload_rows = embedded.rows_from_payload(payload, PAGE_URL)
    check("接口响应认出 5 条", len(from_payload_rows) == len(GOODS), str(len(from_payload_rows)))
    check("接口响应的标题不带 JSON 转义", "HUAWEI" in from_payload_rows[0]["标题"])
    check("空响应返回空列表", embedded.rows_from_payload('{"code":400,"data":[]}', PAGE_URL) == [])

    print("[4] 尾逗号容错")
    check(
        "JS 里的尾逗号不影响解析",
        embedded.pick('<script>var x = {"data":[{"title":"甲甲甲手机","price":"1"},'
                      '{"title":"乙乙乙手机","price":"2"},{"title":"丙丙丙手机","price":"3"},]}</script>')
        is not None,
    )

    print("[5] discover 在真实页面结构上的选择")
    result = discover(HTML, PAGE_URL)
    check("discover 成功", result.get("ok") is True, str(result.get("reason")))
    check("走的是内嵌 JSON", result.get("source") == "embedded", str(result.get("source")))
    check("拿到 5 条", result.get("rows_total") == len(GOODS), str(result.get("rows_total")))
    check(
        "没有把页脚「常见问题」当成数据",
        all("帮助" not in (row.get("标题") or "") for row in
            embedded.build_rows(result["embedded"]["records"], mapping, PAGE_URL)),
    )
    check("字段里带价格这一列", "价格" in (result.get("fields") or {}))

    print("[6] 外链数据脚本（js/data.js）也能认")
    nav_js = (
        '// Auto-generated by build_bookmarks.py v2.0\n'
        'window.NAV_DATA = ' + json.dumps({
            "categories": [{"id": "anime", "name": "影视动漫", "icon": "🎬"}],
            "bookmarks": [
                {"id": "bm_1", "title": "哔哩哔哩 (bilibili)", "url": "https://www.bilibili.com/",
                 "desc": "在线影视/动漫/追番", "addDate": "1791301850", "starred": False},
                {"id": "bm_2", "title": "GitHub 官方主页", "url": "https://github.com/",
                 "desc": "编程开发与镜像站", "addDate": "1791301900", "starred": False},
                {"id": "bm_3", "title": "Z-Library 镜像", "url": "https://z-lib.io/",
                 "desc": "图书文献与知识库", "addDate": "1791301999", "starred": True},
            ],
        }, ensure_ascii=False) + ';\n'
    )
    js_found = embedded.pick_js(nav_js)
    check("从 JS 赋值语句里切出 JSON", js_found is not None)
    if js_found:
        check("认出 3 条书签", js_found["count"] == 3, str(js_found["count"]))
        check("路径是 bookmarks", js_found["path"] == "bookmarks", js_found["path"])
        js_rows = embedded.build_rows(js_found["records"], js_found["mapping"], PAGE_URL)
        check("摘要列被映射出来", "摘要" in js_found["mapping"] and js_rows[0]["摘要"])
        check("addDate 转成日期", js_rows[0]["时间"].startswith("20"), js_rows[0]["时间"])
        check("链接是绝对地址", js_rows[0]["链接"].startswith("https://"), js_rows[0]["链接"])

    print("[7] 空壳页判定")
    shell_html = ('<html><body><div id="app"><p>加载中...</p></div>'
                  '<script src="js/data.js"></script></body></html>')
    normal_html = ("<html><body>" + "".join(
        f'<div class="item"><a href="https://x.com/{i}">第 {i} 条新闻标题</a>'
        f'<p>这里是一段足够长的正文摘要，用来把可见文本撑过阈值。</p></div>'
        for i in range(12)) + "</body></html>")
    check("空壳页被识别出来", universal._looks_like_shell(shell_html) is True)
    check("正常页不会被误判成空壳", universal._looks_like_shell(normal_html) is False)
    check(
        "能从空壳页里挑出数据脚本",
        universal._data_script_urls(shell_html, "https://nav.example.com/")
        == ["https://nav.example.com/js/data.js"],
    )

    print("[8] 商品卡：标题不该把价格一起吞掉")
    cards = "".join(
        '<a class="item-link" href="https://shop.example.com/%d">'
        '<div class="img-wrapper"></div>'
        '<div class="info-wrapper"><div class="info-wrapper-title">'
        '<span class="info-wrapper-title-text">测试商品第 %d 号连衣裙</span></div></div>'
        '<div class="price-wrapper"><span class="price-unit">¥</span>'
        '<span class="price-value">%d.00</span></div></a>' % (i, i, 99 + i)
        for i in range(6)
    )
    shop_html = '<html><body><div class="tbpc-row">' + cards + "</div></body></html>"
    shop = discover(shop_html, "https://shop.example.com/")
    check("商品卡识别成功", shop.get("ok") is True, str(shop.get("reason")))
    shop_rows = rows_of(shop, shop_html)
    check("抽出 6 条", len(shop_rows) == 6, str(len(shop_rows)))
    if shop_rows:
        check("标题是纯标题，没吞掉价格",
              "¥" not in shop_rows[0]["标题"] and "99" not in shop_rows[0]["标题"],
              shop_rows[0]["标题"])
        check("拆成两段的 ¥ / 99.00 被拼回价格列",
              shop_rows[0].get("价格", "").replace(" ", "") == "¥ 99.00".replace(" ", ""),
              str(shop_rows[0].get("价格")))

    print("[9] 时间列不能退化成标题")
    news_html = ("<html><body><ul class=\"news\">" + "".join(
        '<li><a href="https://n.example.com/%d">2026-11-08 第 %d 条新闻标题在这里</a></li>' % (i, i)
        for i in range(5)) + "</ul></body></html>")
    news = discover(news_html, "https://n.example.com/")
    check("日期撞上标题时不硬造时间列", "时间" not in (news.get("fields") or {}),
          str(list((news.get("fields") or {}).keys())))
    check("标题仍然抽得到", bool(rows_of(news, news_html)[0].get("标题")) if news.get("ok") else False)

    print("[10] 广告位单独成页时不该认")
    banner_only = ("<script>var c = " + json.dumps(
        {"data": {"banners": CONFIGS["moduleInfo"][0]["data"]["banners"]}},
        ensure_ascii=False) + ";</script>")
    check("只有广告位时不认", embedded.pick(banner_only) is None)

    print("[11] JSON:API（论坛/headless CMS）")
    detail = {
        "data": {
            "type": "discussions", "id": "2",
            "attributes": {"title": "测试测试", "slug": "2-ce-shi-ce-shi",
                           "createdAt": "2026-11-08T07:00:05+00:00"},
            "relationships": {"user": {"data": {"type": "users", "id": "1"}}},
        },
        "included": [
            {"type": "posts", "id": "2",
             "attributes": {"number": 1, "createdAt": "2026-11-08T07:00:05+00:00",
                            "contentHtml": "<p>测试正文</p>"}},
            {"type": "users", "id": "1",
             "attributes": {"username": "admin", "displayName": "admin"}},
        ],
    }
    api = embedded.from_payload(json.dumps(detail, ensure_ascii=False))
    check("详情形态能认出", api is not None)
    if api:
        check("主贴 + 回复算 1 条（included 里的 posts）", api["count"] == 1, str(api["count"]))
        check("标题从父级补到回复上", api["mapping"].get("标题") == "title")
        check("正文取 contentHtml 并去标签", api["mapping"].get("摘要") == "contentHtml")
        check("作者取关联的 users", api["mapping"].get("作者") == "user")
        rows = embedded.build_rows(api["records"], api["mapping"], "https://bbs.example.com/d/2-x")
        check("正文没有残留 HTML 标签", "<p>" not in rows[0]["摘要"], rows[0]["摘要"])
        check("作者是 admin", rows[0].get("作者") == "admin", str(rows[0].get("作者")))
        check("时间是本地时刻", rows[0]["时间"].startswith("2026-11-08 15:00"),
              rows[0]["时间"])

    listing = {"data": [
        {"type": "posts", "id": str(i), "attributes": {"contentHtml": f"<p>第 {i} 楼</p>",
                                                       "createdAt": "2026-11-08T07:00:05+00:00"},
         "relationships": {"user": {"data": {"type": "users", "id": "1"}}}}
        for i in range(3)
    ], "included": [{"type": "users", "id": "1", "attributes": {"username": "admin"}}]}
    got = embedded.from_payload(json.dumps(listing, ensure_ascii=False))
    check("列表形态认出 3 条", got is not None and got["count"] == 3,
          "" if not got else str(got["count"]))
    check("帖子没标题时用正文开头顶上",
          bool(got) and got["mapping"].get("标题") == "contentHtml")

    print("[12] 嵌套卡片（资讯流）")
    def card(i):
        return {"id": f"AA{i}", "type": "article", "title": f"第 {i} 条新闻标题",
                "abstract": f"第 {i} 条的摘要正文", "url": f"https://www.msn.cn/a{i}",
                "publishedDateTime": "2026-11-13T08:23:05Z",
                "images": [{"url": f"https://img.example.com/{i}.jpg", "width": 720}],
                "provider": {"id": "P1", "name": "格隆汇"}}

    feed = {"nextPageUrl": "/next",
            "sections": [{"subSections": [{"cards": [
                {"type": "infopane", "subCards": [card(1)]},
                {"type": "infopane", "subCards": [card(2), card(3)]},
            ]}]}]}
    nested = embedded.from_payload(json.dumps(feed, ensure_ascii=False))
    check("容器拆开后认出 3 条", nested is not None and nested["count"] == 3,
          "" if not nested else str(nested["count"]))
    if nested:
        check("标题来自内层卡片", nested["mapping"].get("标题") == "title")
        check("摘要认 abstract", nested["mapping"].get("摘要") == "abstract")
        check("时间认 publishedDateTime", nested["mapping"].get("时间") == "publishedDateTime")
        check("作者取 provider.name", nested["mapping"].get("作者") == "provider")
        check("图片取列表里第一个 url", nested["mapping"].get("图片") == "images")
        rows = embedded.build_rows(nested["records"], nested["mapping"],
                                   "https://www.msn.cn/zh-cn/gaming/ai")
        check("图片是字符串不是对象", rows[0]["图片"].startswith("https://img.example.com/1.jpg"),
              rows[0]["图片"])
        check("作者是机构名", rows[0].get("作者") == "格隆汇", str(rows[0].get("作者")))

    plain = {"data": [{"id": str(i), "title": f"商品 {i} 名称", "url": f"https://x.com/{i}"}
                      for i in range(4)]}
    flat = embedded.from_payload(json.dumps(plain, ensure_ascii=False))
    check("普通列表仍是 4 条（没被新逻辑改动）",
          flat is not None and flat["count"] == 4, "" if not flat else str(flat["count"]))

    print("[13] 论坛接口地址识别")
    # 页面里的 apiUrl 是转义过的（斜杠前带反斜杠）。用 chr(92) 拼出来，
    # 免得测试代码本身被多层转义规则搞乱——第一版就是转义在传递中被吃掉，
    # 夹具变成了一串斜杠，断言反而「对」得莫名其妙。
    bs = chr(92)
    escaped = "https:" + bs + "/" + bs + "/bbs.example.com" + bs + "/api"
    page = ('<html><head><title>测试测试 - 校友圈</title></head><body>'
            '<script>flarum.core.app.load({"apiUrl":"' + escaped + '"});</script>'
            "</body></html>")
    urls = platforms.flarum_api_urls(page, "https://bbs.example.com/d/2-ce-shi-ce-shi")
    check("从转义的 apiUrl 里取到接口", urls and urls[0].startswith("https://bbs.example.com/api"),
          str(urls[:1]))
    check("详情页拼出 discussions 接口",
          bool(urls) and "/discussions/2?" in urls[0], str(urls[:1]))
    check("不是论坛页时不给地址",
          platforms.flarum_api_urls(page, "https://bbs.example.com/about") == [])
    check("没有 apiUrl 的页面不给地址",
          platforms.flarum_api_urls("<html><body>hello</body></html>",
                                    "https://x.com/d/2-y") == [])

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
