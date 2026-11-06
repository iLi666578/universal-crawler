"""进度统计自检：让真实前端函数在 Edge 里跑一遍，断言速度 / 已完成 / 剩余。

    python tools/probe_stats.py

不启动服务、不联网：把前端脚本原样抽出来，用固定时钟注入一段模拟进度序列，
再用 --dump-dom 把统计行读回来检查。重点验证两条容易出错的地方：

  * 阶段切换时后端会发不带 rows/pages 的中间态，累计数不能倒回 0
  * 剩余时间按「页均耗时 × 剩余页数」估，别假装知道总共多少条
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "web", "index.html")
OUT_DIR = os.path.join(tempfile.gettempdir(), "statspreview")
BROWSER = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

INJECT = r"""
  let fakeNow = 10000;
  Date.now = () => fakeNow;
  const checks = [];
  const ok = (cond, name) => checks.push((cond ? 'PASS ' : 'FAIL ') + name);
  const steps = [];
  const snap = (tag) => steps.push(tag + ' => ' + $('uStats').textContent.replace(/\s+/g, ' ').trim());
  const text = () => $('uStats').textContent;

  show($('uPanel'), true);
  show($('uProgressBox'), true);

  resetStats('universal', 5);
  fakeNow += 1000; updateStats('universal', { stage: 'fetching' }); snap('打开页面');
  ok(text().indexOf('计算中') >= 0, '还没出数据时明确显示计算中');

  fakeNow += 2000; updateStats('universal', { stage: 'extracted', rows: 20, pages: 1 }); snap('第 1 页');
  ok(text().indexOf('20 条') >= 0, '已完成数量随进度增长');
  ok(text().indexOf('条/秒') >= 0, '显示爬取速度');
  ok(text().indexOf('还剩 4 页') >= 0, '剩余页数 = 计划 5 页 - 已完成 1 页');
  ok(/约 \d+ 秒/.test(text()), '剩余时间按页均耗时估算');

  fakeNow += 2000; updateStats('universal', { stage: 'rendering' }); snap('按钮翻页前的中间态');
  ok(text().indexOf('20 条') >= 0, '中间态不把已完成数倒回 0');
  ok(text().indexOf('已完成 0 条') < 0, '统计只增不减');

  fakeNow += 2000; updateStats('universal', { stage: 'extracted', rows: 40, pages: 2 }); snap('第 2 页');
  ok(text().indexOf('40 条') >= 0, '第二页累计到 40 条');
  ok(text().indexOf('还剩 3 页') >= 0, '剩余页数 = 5 - 2');

  fakeNow += 2000; updateStats('universal', { stage: 'extracted', rows: 60, pages: 5 }); snap('最后一页');
  ok(text().indexOf('即将完成') >= 0, '翻完最后一页不再显示剩余时间');

  finishStats('universal', { written: 60, elapsed: 9.0 }, true); snap('结束');
  ok(text().indexOf('完成') >= 0, '结束后显示完成汇总');
  ok(text().indexOf('平均') >= 0, '结束后显示平均速度');

  ok(humanEta(0.5) === '不到 1 秒', 'ETA 不足 1 秒');
  ok(humanEta(65) === '约 1 分 5 秒', 'ETA 跨分钟');
  ok(humanEta(null) === '计算中…', 'ETA 未知时明确说明');

  /* 适配器模式用另一套字段名，也验一次 */
  resetStats('adapter', 3);
  show($('panel'), true);
  show($('progressBox'), true);
  updateStats('adapter', { phase: 'start', page: 0, pages: 3, written: 0, total_seen: 0 });
  fakeNow += 2000; updateStats('adapter', { phase: 'page', page: 1, pages: 3, written: 12, total_seen: 15 });
  ok($('stats').textContent.indexOf('15 条（新增 12）') >= 0, '适配器区分解析数与新增数');
  ok($('stats').textContent.indexOf('还剩 2 页') >= 0, '适配器剩余页数正确');
  steps.push('适配器 => ' + $('stats').textContent.replace(/\s+/g, ' ').trim());

  const pre = document.createElement('pre');
  pre.id = 'stats-assert';
  pre.textContent = checks.join('\n') + '\n---\n' + steps.join('\n');
  document.body.appendChild(pre);
"""


def main() -> int:
    src = open(HTML, encoding="utf-8").read()
    match = re.search(r"(<script>)(.*?)(</script>)", src, re.S)
    if not match:
        print("没找到前端脚本")
        return 1

    script = match.group(2).replace("boot();", INJECT)
    page_html = (
        src[: match.start()] + match.group(1) + script + match.group(3) + src[match.end():]
    )
    os.makedirs(OUT_DIR, exist_ok=True)
    page = os.path.join(OUT_DIR, "stats.html")
    open(page, "w", encoding="utf-8").write(page_html)

    if not os.path.exists(BROWSER):
        print("没找到 Edge，跳过；预览页已生成：", page)
        return 0

    dom = os.path.join(OUT_DIR, "stats.dom")
    with open(dom, "w", encoding="utf-8") as fh:
        subprocess.run(
            [BROWSER, "--headless=new", "--disable-gpu", "--virtual-time-budget=3000",
             "--user-data-dir=" + os.path.join(OUT_DIR, "profile"),
             "--dump-dom", "file:///" + page.replace("\\", "/")],
            stdout=fh, stderr=subprocess.DEVNULL, timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    raw = open(dom, encoding="utf-8", errors="ignore").read()
    hit = re.search(r'<pre id="stats-assert">(.*?)</pre>', raw, re.S)
    if not hit:
        print("没拿到断言结果，页面可能有 JS 报错")
        return 1

    body = hit.group(1)
    for line in body.splitlines():
        print(" ", line)
    fails = [l for l in body.splitlines() if l.startswith("FAIL")]
    print("\n进度统计断言", f"有 {len(fails)} 项没过" if fails else "全部通过")
    return 1 if fails else 0


if __name__ == "__main__":
    raise SystemExit(main())
