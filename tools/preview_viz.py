"""图表与导出的可视化自检。

    python tools/preview_viz.py

先跑纯 JS 数值断言（聚合、刻度、日期排序、负值处理），断言不过就直接失败、不生成截图。
再用 Edge 无头截两张图肉眼确认：
    chart.png   五种图表长什么样（含负值双向刻度）
    export.png  SVG 转 PNG 之后长什么样（验证中文字体、白底、清晰度）

改了图表或导出逻辑，重跑一次就能同时确认「数算对了」和「图长对了」。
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
const COUNT = { type: 'count' };
const SUM = { type: 'sum', col: '价格' };
const byDay = prepare(aggregate(rows, '时间', COUNT), 'bar', COUNT).items;
const byTitle = prepare(aggregate(rows, '标题', COUNT), 'pie', COUNT).items;
const price = prepare(aggregate(rows, '时间', SUM), 'line', SUM).items;
const many = prepare(aggregate(
  Array.from({ length: 40 }, (_, i) => ({
    '时间': '2026-' + (i < 20 ? '10' : '11') + '-' + String(i < 20 ? i + 12 : i - 19).padStart(2, '0')
  })), '时间', COUNT), 'line', COUNT).items;
const negSample = [
  { key: '站点 A', value: 30, sum: 30, n: 1 },
  { key: '站点 B', value: -20, sum: -20, n: 1 },
  { key: '站点 C', value: 10, sum: 10, n: 1 }
];
"""

CHART_PAGE = r"""
const parts = [
  ['柱状图 · 按天统计条数', svgBar(byDay)],
  ['折线图 · 按天汇总价格', svgLine(price)],
  ['扇形图 · 按标题占比', svgPie(byTitle, '条数')],
  ['折线图 · 40 天（不再截断，标签抽稀）', svgLine(many)],
  ['柱状图 · 含负值的双向刻度', svgBar(negSample)],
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


ASSERT = r"""
let failures = 0;
function ok(cond, name) {
  if (cond) { console.log('  PASS  ' + name); }
  else { console.error('  FAIL  ' + name); failures += 1; }
}
function near(a, b) { return Math.abs(a - b) < 1e-6; }
const COUNT = { type: 'count' };
const AVG = { type: 'avg', col: '价格' };
const SUM = { type: 'sum', col: '价格' };

/* 1. avg 模式下「其他」必须是加权总均值，不能把各组的平均值相加 */
const avgRows = [];
for (let i = 0; i < 15; i++) avgRows.push({ '来源': 'S' + i, '价格': String(50 + i * 10) });
const avgAll = aggregate(avgRows, '来源', AVG);
const avgOut = prepare(avgAll, 'bar', AVG);
const other = avgOut.items.filter((d) => d.key === '其他')[0];
ok(!!other, 'avg：超出 12 类时生成「其他」');
const tail = avgAll.slice().sort((a, b) => b.value - a.value).slice(12);
const expected = tail.reduce((s, d) => s + d.sum, 0) / tail.reduce((s, d) => s + d.n, 0);
const wrong = tail.reduce((s, d) => s + d.value, 0);
ok(near(other.value, expected), 'avg：「其他」= 总和/总数 ' + expected + '，不是平均值相加 ' + wrong);
ok(other.value < 200, 'avg：「其他」落在原有量级内');

/* 2. 分组键不再截断长文本 */
const longA = '《无畏契约》不停机更新公告：2026 年 11 月版本说明（一）';
const longB = '《无畏契约》不停机更新公告：2026 年 11 月版本说明（二）';
const longOut = aggregate([{ t: longA }, { t: longB }], 't', COUNT);
ok(longOut.length === 2 && longOut.every((d) => d.value === 1), '前 18 字相同的两条长标题各计 1 条');

/* 3. 负值：双向刻度、零基线、图形不出界 */
const neg = [
  { key: 'A', value: 30, sum: 30, n: 1 },
  { key: 'B', value: -20, sum: -20, n: 1 },
  { key: 'C', value: 10, sum: 10, n: 1 }
];
const ns = scaleFor(-20, 30);
ok(ns.bottom < 0 && ns.top > 0 && ns.step > 0, 'scaleFor 在有负值时生成双向刻度');
const pos = scaleFor(0, 83);
ok(pos.bottom === 0 && pos.top >= 83, 'scaleFor 对全正值仍从 0 起');
const barSvg = svgBar(neg);
const re = /<rect x="([\d.]+)" y="([\d.]+)" width="([\d.]+)" height="([\d.]+)"/g;
let m, rects = [];
while ((m = re.exec(barSvg)) !== null) rects.push(m);
ok(rects.length === 3, '负值柱状图画出了 3 根柱子');
ok(rects.every((r) => Number(r[2]) >= 0 && Number(r[2]) + Number(r[4]) <= 350), '柱子坐标与高度都在画布内');
ok(barSvg.indexOf('stroke="#B4B2A9"') >= 0, '负值柱状图画出了零基线');
const lineSvg = svgLine(neg);
const cyRe = /cy="([\d.]+)"/g;
let cm, cys = [];
while ((cm = cyRe.exec(lineSvg)) !== null) cys.push(Number(cm[1]));
ok(cys.length === 3 && cys.every((v) => v >= 28 && v <= 266), '折线数据点都落在绘图区内');
ok(lineSvg.indexOf('stroke="#B4B2A9"') >= 0, '负值折线图也画出零基线');

/* 4. 日期：不截断、排序稳定、混入空值不破坏时间轴 */
const days = [];
for (let i = 0; i < 40; i++) {
  const month = i < 20 ? '10' : '11';
  const day = i < 20 ? i + 12 : i - 19;
  days.push({ '时间': '2026-' + month + '-' + String(day).padStart(2, '0') });
}
days.push({ '时间': '' });
const dayAll = aggregate(days, '时间', COUNT);
const dayOut = prepare(dayAll, 'line', COUNT);
ok(dayOut.items.length === 40, '40 天全部保留，不再静默截断到 24 天');
ok(dayOut.items[0].key === '2026-10-12' && dayOut.items[39].key === '2026-11-20', '日期按时间升序');
ok(dayOut.notes.join(' ').indexOf('缺少有效日期') >= 0, '被排除的空日期有明确说明');
const pieOut = prepare(dayAll, 'pie', COUNT);
ok(pieOut.items.length <= 11, '饼图遇到时间维度也不会让图例溢出');
const Y = String(new Date().getFullYear());
const mixed = prepare(aggregate(
  [{ '时间': Y + '-11-01 09:00' }, { '时间': '10-31 08:00' }], '时间', COUNT), 'line', COUNT);
ok(mixed.items[0].key === Y + '-10-31' && mixed.items[1].key === Y + '-11-01',
   '带年份 / 不带年份两种日期混排仍按时间升序');

/* 5. 整数指标的刻度不出现被四舍五入的小数 */
ok(scaleFor(0, 1, true).step >= 1, '整数指标的最小刻度不小于 1');
ok(fmtAxis(0.25, 0.25) === '0.25' && fmtAxis(2.5, 0.5) === '2.5',
   '小数刻度按精度显示，不把 0.25 写成 0.3');
const onePerDay = svgLine(Array.from({ length: 40 }, () => ({ key: 'D', value: 1, sum: 1, n: 1 })));
const axisRe = /fill="#9A9890">([^<]+)<\/text>/g;
let am, axis = [];
while ((am = axisRe.exec(onePerDay)) !== null) axis.push(am[1]);
ok(axis.length > 0 && axis.every((s) => Number.isInteger(Number(s))), '每天 1 条时轴刻度全是整数');

/* 6. 维度语义与摘要：分类维度不能当趋势看，求和必须能算出合计 */
const catRows = [
  { '标题': '【2025安赛龙系列】10688YX 男款运动POLO衫', '价格': '920' },
  { '标题': '【2025安赛龙系列】15227YX 男款运动短裤', '价格': '850' },
  { '标题': '【2025安赛龙系列】10687YX 男款运动背心', '价格': '780' }
];
const catAgg = aggregate(catRows, '标题', SUM);
ok(dimensionKind(catAgg) === 'category', '商品标题构成的维度判为分类');
const catStats = summaryStats(catAgg, SUM);
ok(near(catStats.value, 2550) && catStats.n === 3, '求和摘要 = 各项之和 2550，样本 3 条');
const dayAgg = aggregate(
  [{ '时间': '2026-11-01' }, { '时间': '2026-11-02' }, { '时间': '2026-11-03' }], '时间', COUNT);
ok(dimensionKind(dayAgg) === 'time', '日期维度判为时间序列');
const AVG_V = { type: 'avg', col: 'v' };
const avgAgg = aggregate(
  [{ 'g': 'A', 'v': '10' }, { 'g': 'A', 'v': '20' }, { 'g': 'B', 'v': '60' }], 'g', AVG_V);
const avgStats = summaryStats(avgAgg, AVG_V);
ok(near(avgStats.value, 30), '平均摘要是加权平均 (10+20+60)/3 = 30');
ok(dimensionKind(aggregate([{ 'g': '只有一个' }], 'g', COUNT)) === 'single', '单分类维度单独标记');

/* 7. 长标题共享前缀时，轴标签要露出差异部分，不能全部截成同一个 */
const longKeys = [
  '【2025安赛龙系列】10688YX 男款运动POLO衫',
  '【2025安赛龙系列】15227YX 男款运动短裤',
  '【2025安赛龙系列】10687YX 男款运动背心'
];
const affix = commonAffix(longKeys);
ok(affix.pre.indexOf('【2025安赛龙系列】') === 0, '识别出公共前缀');
ok(shortKey(longKeys[0], affix).indexOf('10688YX') === 0, '剥离前缀后标签从商品编号开始');
ok(shortKey(longKeys[0], affix) !== shortKey(longKeys[1], affix), '不同商品的标签不再相同');
const lineCatSvg = svgLine(prepare(catAgg, 'line', SUM).items);
const labelRe = /<text[^>]*fill="#6E6C64"[^>]*>([^<]*)<\/text>/g;
let lm, chartLabels = [];
while ((lm = labelRe.exec(lineCatSvg)) !== null) chartLabels.push(lm[1]);
ok(chartLabels.length >= 3 && new Set(chartLabels).size === chartLabels.length, '折线横轴标签互不相同');

/* 8. 纵轴刻度：大数缩成万 / 亿 / 万亿，整条轴单位一致，且短到不会被画布裁掉。
     以前 10 位编号当指标时，左边距只有 58px，标签被裁成三个一样的 10,000,000。 */
const hugeTicks = ticksOf(scaleFor(0, 1.5e13));
ok(hugeTicks.every((t) => t.text.length <= 6),
   '万亿级刻度不超过 6 个字符：' + hugeTicks.map((t) => t.text).join(' / '));
ok(new Set(hugeTicks.map((t) => t.text)).size === hugeTicks.length, '刻度文字互不相同');
ok(hugeTicks.filter((t) => t.v !== 0).every((t) => /万亿$/.test(t.text)), '整条轴统一用「万亿」');
const midTicks = ticksOf(scaleFor(0, 1e6));
ok(midTicks.filter((t) => t.v !== 0).every((t) => /万$/.test(t.text)), '百万级统一用「万」，不会和千分位混排');
const plainTicks = ticksOf(scaleFor(0, 1e4));
ok(plainTicks.every((t) => !/万|亿/.test(t.text)), '一万以内仍用千分位原样显示');

/* 9. 编号 / SKU 这类列是标识不是度量，不能进指标，也不该当维度 */
const idRows = [
  { '编号': '100320690689', '价格': '5999.00', '店铺': 'A' },
  { '编号': '100320716471', '价格': '9498.00', '店铺': 'B' }
];
ok(isIdentifierColumn(idRows, '编号'), '编号列被识别成主键');
ok(!isIdentifierColumn(idRows, '价格'), '价格列不会被误判成主键');
ok(cardinality(idRows, '店铺') === 2 && cardinality(idRows, '编号') === 2, 'cardinality 数的是不同取值');

/* 10. 坐标轴自己要说明是什么，否则用户只能猜 */
const titled = svgBar(
  prepare(aggregate([{ g: 'A' }, { g: 'B' }, { g: 'C' }], 'g', COUNT), 'bar', COUNT).items,
  { x: '店铺', y: '数量（条数）' }
);
ok(titled.indexOf('横轴 · 店铺') >= 0, '横轴写明维度');
ok(titled.indexOf('纵轴 · 数量（条数）') >= 0, '纵轴写明指标');
ok(titled.indexOf('rotate(-90') >= 0, '纵轴标题竖排，不占绘图区');
ok(svgBar(prepare(aggregate([{ g: 'A' }, { g: 'B' }], 'g', COUNT), 'bar', COUNT).items)
   .indexOf('横轴') < 0, '没传 axis 时不画轴标题（预览脚本和旧调用保持兼容）');

/* 8. 指标语义：中位数 / 最大 / 最小 / 销售额（单价 × 销量） */
const priceRows = [
  { 'g': 'A', '价格': '100' },
  { 'g': 'A', '价格': '1000' },
  { 'g': 'A', '价格': '120' },
  { 'g': 'B', '价格': '300' }
];
const MED = { type: 'median', col: '价格' };
const medA = aggregate(priceRows, 'g', MED).filter((d) => d.key === 'A')[0];
ok(near(medA.value, 120), '中位数：A 组 100/120/1000 → 120，不被极端值拉高');
const avgA = aggregate(priceRows, 'g', { type: 'avg', col: '价格' }).filter((d) => d.key === 'A')[0];
ok(near(avgA.value, 1220 / 3), '同一组平均被 1000 拉高，说明中位数的必要性');
ok(near(aggregate(priceRows, 'g', { type: 'max', col: '价格' }).filter((d) => d.key === 'A')[0].value, 1000), '最大 = 1000');
ok(near(aggregate(priceRows, 'g', { type: 'min', col: '价格' }).filter((d) => d.key === 'A')[0].value, 100), '最小 = 100');
ok(near(median([1, 2, 3, 4]), 2.5) && near(median([5]), 5) && near(median([]), 0), '中位数：偶数取中间均值，单值/空值不报错');

const PROD = { type: 'prod', col: '单价', col2: '销量' };
const prodRows = [
  { '商品': 'X', '单价': '20', '销量': '3' },
  { '商品': 'X', '单价': '20', '销量': '4' },
  { '商品': 'Y', '单价': '50', '销量': '2' }
];
const prodAgg = aggregate(prodRows, '商品', PROD);
ok(near(prodAgg.filter((d) => d.key === 'X')[0].value, 140), '销售额：X 组 20×3 + 20×4 = 140');
const prodStats = summaryStats(prodAgg, PROD);
ok(near(prodStats.value, 240) && prodStats.n === 3, '销售额合计 140 + 100 = 240，样本 3 条');

/* 9. 「其他」合并时，中位数按原始值重算，不能把各组中位数相加 */
const manyRows = [];
for (let i = 0; i < 30; i++) manyRows.push({ '类': 'C' + i, '值': String(i + 1) });
const MED_MANY = { type: 'median', col: '值' };
const medOther = prepare(aggregate(manyRows, '类', MED_MANY), 'bar', MED_MANY)
  .items.filter((d) => d.key === '其他')[0];
const tailMed = median(Array.from({ length: 18 }, (_, i) => i + 1));
ok(near(medOther.value, tailMed), '「其他」的中位数 = 合并后原始值的中位数 ' + tailMed);

/* 10. 最大/最小价格要能追溯到具体商品 */
const extRows = [
  { '标题': '【2025安赛龙系列】10688YX 男款运动POLO衫', '价格': '¥ 920', '链接': 'https://example.com/a' },
  { '标题': '【2025安赛龙系列】AC810YX 运动护腕', '价格': '¥ 80', '链接': 'https://example.com/b' }
];
const extMax = extremeOf(extRows, '价格', true);
const extMin = extremeOf(extRows, '价格', false);
ok(extMax.value === 920 && extMax.row['标题'].indexOf('10688YX') >= 0, '最大值能找到对应商品');
ok(extMin.value === 80 && extMin.row['标题'].indexOf('AC810YX') >= 0, '最小值能找到对应商品');
ok(nameColumn(['标题', '链接', '价格'], extRows) === '标题', '名称列选标题，不选链接或价格');
ok(nameColumn(['链接', '价格'], extRows) === undefined, '只有链接和数值时不硬选名称列');

console.log(failures ? '\n数值断言有 ' + failures + ' 项没过' : '\n数值断言全部通过');
if (failures) process.exitCode = 1;
"""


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

    # 纯函数数值断言：不依赖浏览器，改图表逻辑后能立刻发现算错数
    assert_script = os.path.join(OUT_DIR, "assert.js")
    with open(assert_script, "w", encoding="utf-8") as fh:
        fh.write(PRELUDE + block + ASSERT)
    print("数值断言…")
    if subprocess.run(["node", assert_script], check=False).returncode != 0:
        print("断言没过，不再生成截图")
        return 1

    # 图表页：用 node 生成静态 HTML
    script = os.path.join(OUT_DIR, "chart.js")
    chart_page = os.path.join(OUT_DIR, "chart.html")
    with open(script, "w", encoding="utf-8") as fh:
        fh.write(PRELUDE + block + SAMPLE + CHART_PAGE)
    subprocess.run(["node", script, chart_page], check=True)
    print("截图 chart…")
    shot(chart_page, os.path.join(OUT_DIR, "chart.png"), 3000)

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
