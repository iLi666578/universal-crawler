"""关键词命中的界面效果自检。

    python tools/preview_keyword.py

不联网、不启动服务：把前端脚本原样抽出来，去掉 boot()，
在 IIFE 内部注入一份模拟的 /rows 响应后直接渲染结果表格，
再用 Edge 无头截图。生成两张图：

    keyword.png          通用抓取面板的命中效果
    keyword-adapter.png  站点适配器面板的命中效果（另一条渲染路径）

用来肉眼确认常驻关键词栏、命中高亮、命中列、提示文案的版式。
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "web", "index.html")
OUT_DIR = os.path.join(tempfile.gettempdir(), "keywordpreview")
BROWSER = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

PREVIEW_JS = r"""
  const mock = {
    total: 4, parsed_total: 4, hit_count: 2, keyword: '新英雄 皮肤',
    columns: ['标题', '时间', '链接', '命中片段', '命中位置', '命中次数', '原文'],
    rows: [
      {
        '标题': '新英雄遐思登场', '时间': '2026-11-05 10:00',
        '链接': 'https://example.com/a/1',
        '命中片段': '…第二段提到新英雄的技能与皮肤，后面还有很多内容来说明这次更新的具体改动，包括地图轮换与匹配机制…',
        '命中位置': '第 3 段', '命中次数': 3,
        '原文': 'https://example.com/a/1#:~:text=%E7%9A%AE%E8%82%A4'
      },
      { '标题': '版本平衡性调整公告', '时间': '2026-11-04 09:00', '链接': 'https://example.com/a/2' },
      {
        '标题': '瓦友节三周年启航', '时间': '2026-11-03 09:00',
        '链接': 'https://example.com/a/3',
        '命中片段': '…本次活动会带来新英雄主题的限定皮肤与系列外观，具体参与方式见正文第二部分…',
        '命中位置': '第 2 段 · 标题', '命中次数': 1,
        '原文': 'https://example.com/a/3#:~:text=%E7%9A%AE%E8%82%A4'
      },
      { '标题': '安全站与巡查团上新', '时间': '2026-11-02 09:00', '链接': 'https://example.com/a/4' }
    ]
  };

  window.fetch = async function () { return { ok: true, json: async () => mock }; };
  show($('emptyState'), false);
  show($('uPanel'), true);
  $('kwInput').value = '新英雄 皮肤';
  $('kwMode').value = 'any';
  $('kwOnly').checked = false;
  renderTableFromJob('probe', [], [], {
    visible: false, method: 'http', logged_in: false,
    requested_pages: 1, pages: 1, elapsed: 1.2, stopped_reason: null
  });
"""

# 站点适配器走的是另一条渲染函数，关键词栏常驻之后它也得能用
PREVIEW_ADAPTER_JS = PREVIEW_JS.replace(
    "  renderTableFromJob('probe', [], [], {\n"
    "    visible: false, method: 'http', logged_in: false,\n"
    "    requested_pages: 1, pages: 1, elapsed: 1.2, stopped_reason: null\n"
    "  });",
    "  renderAdapterRows('probe', {\n"
    "    written: 4, parsed: 4, duplicate: 0, elapsed: 1.2,\n"
    "    requests: [], page_log: [], same_request: false, stalled_pages: 0\n"
    "  });",
).replace("show($('uPanel'), true);", "show($('panel'), true);")

# replace 没匹配上时会静默产出一份和通用模式一样的预览，必须挡住
assert PREVIEW_ADAPTER_JS != PREVIEW_JS, "适配器预览脚本替换失败"
assert "renderAdapterRows('probe'" in PREVIEW_ADAPTER_JS, "适配器预览没切到 renderAdapterRows"
assert "show($('panel'), true)" in PREVIEW_ADAPTER_JS, "适配器预览没切到 panel"

PAGES = [
    ("keyword.html", "keyword.png", PREVIEW_JS),
    ("keyword-adapter.html", "keyword-adapter.png", PREVIEW_ADAPTER_JS),
]


def main() -> int:
    html = open(HTML, encoding="utf-8").read()
    match = re.search(r"(<script>)(.*?)(</script>)", html, re.S)
    if not match:
        print("没找到前端脚本")
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)
    for page_name, png_name, preview_js in PAGES:
        # 必须替换掉 boot() 本身：预览代码要留在 IIFE 内部才拿得到 $ / show / renderTableFromJob
        script = match.group(2).replace("boot();", preview_js)
        page_html = (
            html[: match.start()]
            + match.group(1)
            + script
            + match.group(3)
            + html[match.end() :]
        )
        page = os.path.join(OUT_DIR, page_name)
        with open(page, "w", encoding="utf-8") as fh:
            fh.write(page_html)

        if not os.path.exists(BROWSER):
            print("没找到 Edge，跳过截图；预览页已生成：", page)
            continue

        png = os.path.join(OUT_DIR, png_name)
        subprocess.run(
            [
                BROWSER, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                "--virtual-time-budget=3000", "--window-size=1500,1150",
                "--user-data-dir=" + os.path.join(OUT_DIR, "profile-" + page_name),
                "--screenshot=" + png,
                "file:///" + page.replace("\\", "/"),
            ],
            timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        print("截图：", png, "%.0f KB" % (os.path.getsize(png) / 1024))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
