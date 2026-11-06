"""图片提示条的界面自检。

    python tools/preview_images.py

不联网、不启动服务：把前端脚本抽出来，注入一份带 images 字段的结果，
用 Edge 无头截图。产出：

    images.png          通用抓取面板：有重复、有失败、到张数上限
    images-empty.png    没有可下图时的说明
    images-adapter.png  站点适配器面板（另一条渲染路径）

用来确认摘要行不会折成三行、按钮没被挤掉。
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "web", "index.html")
OUT_DIR = os.path.join(tempfile.gettempdir(), "imagepreview")
BROWSER = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

MOCK_HEAD = r"""
  const rows = [
    { '标题': '新英雄遐思登场', '时间': '2026-11-05', '图片': 'https://cdn.example.com/a.jpg' },
    { '标题': '版本平衡性调整公告', '时间': '2026-11-04', '图片': 'https://cdn.example.com/b.jpg' },
    { '标题': '瓦友节三周年启航', '时间': '2026-11-03', '图片': 'https://cdn.example.com/c.jpg' },
    { '标题': '安全站与巡查团上新', '时间': '2026-11-02', '图片': 'https://cdn.example.com/d.jpg' }
  ];
  window.fetch = async function () {
    return { ok: true, json: async () => ({
      total: 4, parsed_total: 4, hit_count: 0, keyword: '',
      columns: ['标题', '时间', '图片'], rows: rows
    }) };
  };
  show($('emptyState'), false);
"""

OK_IMAGES = """
    images: {
      ok: true,
      name: 'news-sina-com-cn_20261106-1923',
      dir: 'out/images/news-sina-com-cn_20261106-1923',
      column: '图片', title_column: '标题',
      total: 480, duplicate: 12, saved: 455, skipped: 3, failed: 10,
      bytes: 94371840, stopped: 'count',
      reasons: { 'HTTP 403': 7, '超时': 3 }
    }
"""

EMPTY_IMAGES = """
    images: { ok: false, total: 0, reason: '表里没有装图片地址的列' }
"""

UNIVERSAL = MOCK_HEAD + r"""
  show($('uPanel'), true);
  $('kwInput').value = '';
  renderTableFromJob('probe', [], [], {
    visible: false, method: 'browser', logged_in: false,
    requested_pages: 2, pages: 2, elapsed: 6.4, stopped_reason: null,
""" + OK_IMAGES + r"""
  });
"""

UNIVERSAL_EMPTY = MOCK_HEAD + r"""
  show($('uPanel'), true);
  $('kwInput').value = '';
  renderTableFromJob('probe', [], [], {
    visible: false, method: 'http', logged_in: false,
    requested_pages: 1, pages: 1, elapsed: 1.2, stopped_reason: null,
""" + EMPTY_IMAGES + r"""
  });
"""

ADAPTER = MOCK_HEAD.replace("show($('emptyState'), false);", "show($('emptyState'), false);\n  show($('panel'), true);") + r"""
  $('kwInput').value = '';
  $('adapterName').textContent = '某电商 · 搜索结果';
  renderAdapterRows('probe', {
    written: 4, parsed: 4, duplicate: 0, elapsed: 3.1,
    requests: [], page_log: [], same_request: false, stalled_pages: 0,
""" + OK_IMAGES + r"""
  });
"""

PAGES = [
    ("images.html", "images.png", UNIVERSAL, "通用抓取 · 图片下载完成"),
    ("images-empty.html", "images-empty.png", UNIVERSAL_EMPTY, "通用抓取 · 没有可下图"),
    ("images-adapter.html", "images-adapter.png", ADAPTER, "站点适配器 · 图片下载完成"),
]

# 模板拼错时会静默生成一模一样的三张图，先挡住
assert "images:" in UNIVERSAL and "reason:" in UNIVERSAL_EMPTY
assert "renderAdapterRows" in ADAPTER
assert "renderTableFromJob" in UNIVERSAL


def main() -> int:
    html = open(HTML, encoding="utf-8").read()
    match = re.search(r"(<script>)(.*?)(</script>)", html, re.S)
    if not match:
        print("没找到前端脚本")
        return 1

    os.makedirs(OUT_DIR, exist_ok=True)
    for page_name, png_name, preview_js, label in PAGES:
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
                "--virtual-time-budget=3000", "--window-size=1500,1000",
                "--user-data-dir=" + os.path.join(OUT_DIR, "profile-" + page_name),
                "--screenshot=" + png,
                "file:///" + page.replace("\\", "/"),
            ],
            timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        size = os.path.getsize(png) / 1024 if os.path.exists(png) else 0
        print(f"{label}\n  截图：{png}  {size:.0f} KB")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
