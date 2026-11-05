"""图表与导出的可视化自检。

    python tools/preview_viz.py

生成两个页面并用 Edge 无头截图：
    chart.png   三种图表长什么样
    export.png  SVG 转 PNG 之后长什么样（验证中文字体、白底、清晰度）

改了图表或导出逻辑，重跑一次就能肉眼确认。
"""

from __future__ import annotations

import os
import subprocess
import tempfile

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
HTML = os.path.join(BASE, "web", "index.html")
OUT_DIR = os.path.join(tempfile.gettempdir(), "vizpreview")
BROWSER = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"

PRELUDE = r"""
const esc = (s) => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
"""

SAMPLE = r"""
const rows = [];
const titles = ['《无畏契约》不停机更新公告', 'Wegame 集结开瓦', '安全站与巡查团上新', '瓦友节三周年启航', '新英雄遐思登场'];
for (let i = 0; i < 96; i++) {
  rows.push({
    '标题': titles[i % 5],
    '时间': '2026-10-' + String(26 + (i % 6)).padStart(2, '0') + ' 10:00:00',
    '价格': String(50 + (i % 9) * 10)
  });
}
const byDay = prepare(aggregate(rows, '时间', { type: 'count' }), 'bar');
const byTitle = prepare(aggregate(rows, '标题', { type: 'count' }), 'pie');
const price = prepare(aggregate(rows, '时间', { type: 'sum', col: '价格' }), 'line');
const many = prepare(aggregate(
  Array.from({ length: 28 }, (_, i) => ({ '时间': '2026-11-' + String(1 + i).padStart(2, '0') })),
  '时间', { type: 'count' }), 'line');
"""

CHART_PAGE = r"""
const parts = [
  ['柱状图 · 按天统计条数', svgBar(byDay)],
  ['折线图 · 按天汇总价格', svgLine(price)],
  ['扇形图 · 按标题占比', svgPie(byTitle, '条数')],
  ['折线图 · 28 天（标签抽稀）', svgLine(many)],
];
const css = 'body{margin:0;padding:24px;background:#F6F6F3;font-family:-apple-system,"Microsoft YaHei",sans-serif}'
  + '.box{background:#fff;border:1px solid #E5E3DB;border-radius:12px;padding:16px 18px;margin-bottom:16px}'
  + 'h2{font-size:13px;font-weight:500;margin:0 0 8px;color:#1E1E1B}'
  + 'svg{width:100%;height:auto;display:block}';
require('fs').writeFileSync(process.argv[2],
  '<!doctype html><html><head><meta charset="utf-8"><style>' + css + '</style></head><body>'
  + parts.map(p => '<div class="box"><h2>' + p[0] + '</h2>' + p[1] + '</div>').join('')
  + '</body></html>');
console.log('图表页已生成');
"""

# 复刻 buildExportSvg + exportChart 里真正跑的那段转换，验证 WebView2 能不能吃下
EXPORT_PAGE = r"""
const SVG_NS = 'http://www.w3.org/2000/svg';

function buildExportSvg(svgEl, note) {
  const clone = svgEl.cloneNode(true);
  const box = (svgEl.getAttribute('viewBox') || '0 0 880 350').trim().split(/\s+/).map(Number);
  const w = box[2] || 880, h = box[3] || 350;
  clone.setAttribute('xmlns', SVG_NS);
  clone.setAttribute('width', w);
  clone.setAttribute('height', h);
  clone.setAttribute('font-family', '-apple-system, "Microsoft YaHei", "PingFang SC", sans-serif');
  const bg = document.createElementNS(SVG_NS, 'rect');
  bg.setAttribute('width', w); bg.setAttribute('height', h); bg.setAttribute('fill', '#FFFFFF');
  clone.insertBefore(bg, clone.firstChild);
  if (note) {
    const t = document.createElementNS(SVG_NS, 'text');
    t.setAttribute('x', 16); t.setAttribute('y', 18);
    t.setAttribute('font-size', '11'); t.setAttribute('fill', '#9A9890');
    t.textContent = note;
    clone.appendChild(t);
  }
  return { clone: clone, w: w, h: h };
}

document.getElementById('src').innerHTML = svgBar(byDay);
const svgEl = document.querySelector('#src svg');
const built = buildExportSvg(svgEl, '时间 / 条数（导出测试）');
const source = new XMLSerializer().serializeToString(built.clone);

const blob = new Blob([source], { type: 'image/svg+xml;charset=utf-8' });
const url = URL.createObjectURL(blob);
const img = new Image();

img.onload = function () {
  const scale = 2;
  const canvas = document.createElement('canvas');
  canvas.width = Math.round(built.w * scale);
  canvas.height = Math.round(built.h * scale);
  const ctx = canvas.getContext('2d');
  ctx.fillStyle = '#FFFFFF';
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
  URL.revokeObjectURL(url);

  const data = canvas.toDataURL('image/png');
  const size = Math.round(data.length * 0.75 / 1024);
  document.body.innerHTML =
    '<h2>' + canvas.width + ' x ' + canvas.height + '，约 ' + size + ' KB</h2>'
    + '<img src="' + data + '">'
    + '<p class="tip">能看到完整柱状图、白底、中文标签清晰，就说明导出链路正常。</p>';
};

img.onerror = function () {
  document.body.innerHTML = '<h2>FAILED</h2>';
};

img.src = url;
"""

EXPORT_CSS = (
    'body{margin:0;padding:24px;background:#F6F6F3;font-family:-apple-system,"Microsoft YaHei",sans-serif}'
    'h2{font-size:13px;font-weight:500;margin:0 0 12px;color:#1E1E1B}'
    'img{width:100%;max-width:1000px;border:1px solid #D3D0C6;border-radius:8px;display:block;background:#fff}'
    '.tip{font-size:12px;color:#6E6C64;margin-top:10px}'
)


def shot(page: str, png: str, height: int) -> None:
    if not os.path.exists(BROWSER):
        print("没找到 Edge，跳过截图")
        return
    subprocess.run(
        [
            BROWSER,
            "--headless=new",
            "--disable-gpu",
            "--hide-scrollbars",
            f"--window-size=1180,{height}",
            f"--screenshot={png}",
            "file:///" + page.replace("\\", "/"),
        ],
        timeout=90,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    print(f"  -> {os.path.basename(png)} {os.path.getsize(png) / 1024:.0f} KB")


def main() -> int:
    source = open(HTML, encoding="utf-8").read()
    block = source[source.index("const PALETTE"):source.index("/* ---------------- 控制 ---------------- */")]

    os.makedirs(OUT_DIR, exist_ok=True)

    # 图表页：用 node 生成静态 HTML
    script = os.path.join(OUT_DIR, "chart.js")
    chart_page = os.path.join(OUT_DIR, "chart.html")
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(PRELUDE + block + SAMPLE + CHART_PAGE)
    subprocess.run(["node", script, chart_page], check=True)
    print("截图 chart…")
    shot(chart_page, os.path.join(OUT_DIR, "chart.png"), 1960)

    # 导出页：直接在页面里跑转换，需要等 img.onload
    export_page = os.path.join(OUT_DIR, "export.html")
    html = (
        '<!doctype html><html><head><meta charset="utf-8"><style>' + EXPORT_CSS
        + '</style></head><body><div id="src" style="display:none"></div><h2>转换中…</h2>'
        + '<script>' + PRELUDE + block + SAMPLE + EXPORT_PAGE + '</script></body></html>'
    )
    open(export_page, "w", encoding="utf-8").write(html)
    print("截图 export…")
    shot(export_page, os.path.join(OUT_DIR, "export.png"), 900)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
