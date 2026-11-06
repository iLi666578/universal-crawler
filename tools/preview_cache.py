"""缓存面板的界面自检。

    python tools/preview_cache.py

不联网、不启动服务：把前端脚本抽出来，塞一份假的缓存数据，
用 Edge 无头截图。产出：

    cache-main.png     缓存占用明细（四项 + 合计）
    cache-images.png   图片任务列表（打开 / 删 / 清空全部）
    cache-logins.png   登录态列表（逐个退出）

重点看两件事：四项数字加起来是不是等于合计；按钮有没有被挤掉。
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "web", "index.html")
OUT_DIR = os.path.join(tempfile.gettempdir(), "cachepreview")
BROWSER = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

# 四项必须自洽：CSV(78) + 图片(320) + 登录态(45) + 临时(5) ≈ 448 MB
# 这和 storage_report 的算式一致：out 含 images，所以要减掉再相加。
DATA = r"""
  // 400 MB 级别的一组数，用来验证"四项之和 = 合计"读起来不别扭
  const MB = 1024 * 1024;
  cacheUI.data = {
    s: {
      total: 78 * MB + 320 * MB + 45 * MB + 5 * MB,
      out: 398 * MB,            // 含图片
      images: 320 * MB,
      state: 32768,
      browser: 45 * MB,
      temp: 5 * MB,
      temp_dirs: 2
    },
    sets: [
      { name: 'news.sina.com.cn_20261106-1923', files: 120, bytes: 180 * MB,
        mtime: Math.floor(new Date(2026, 10, 6, 19, 23).getTime() / 1000) },
      { name: 'thepaper.cn_20261105-1042', files: 86, bytes: 92 * MB,
        mtime: Math.floor(new Date(2026, 10, 5, 10, 42).getTime() / 1000) },
      { name: '36kr.com_20261104-0918', files: 43, bytes: 48 * MB,
        mtime: Math.floor(new Date(2026, 10, 4, 9, 18).getTime() / 1000) }
    ],
    sessions: [
      { host: 'news.sina.com.cn', logged_in: true },
      { host: 'weibo.com', logged_in: true },
      { host: 'thepaper.cn', logged_in: false }
    ]
  };
  $('cleanBtn').textContent = '缓存 ' + humanSize(cacheUI.data.s.total);
  show($('cachePop'), true);
"""

MAIN = DATA + "  cacheUI.view = 'main';\n  renderCache();\n"
IMAGES = DATA + "  cacheUI.view = 'images';\n  renderCache();\n"
LOGINS = DATA + "  cacheUI.view = 'logins';\n  renderCache();\n"

PAGES = [
    ("cache-main.html", "cache-main.png", MAIN, "缓存占用 · 四项明细"),
    ("cache-images.html", "cache-images.png", IMAGES, "缓存占用 · 图片任务"),
    ("cache-logins.html", "cache-logins.png", LOGINS, "缓存占用 · 登录态"),
]

# 模板拼错时会静默生成几张一模一样的图，先挡住
assert "cacheUI.data" in MAIN
assert "renderCache();" in MAIN and "renderCache();" in IMAGES
assert "state: 32768" in DATA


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
                "--virtual-time-budget=2500", "--window-size=980,720",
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
