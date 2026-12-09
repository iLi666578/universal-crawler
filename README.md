# 翔的爬虫 · Universal Crawler

给一个网址，自动识别列表并抓成表格。**不用写选择器**，能批量、能看图、登录一次就能自动续跑。

## 下载

到 [Releases](https://github.com/iLi666578/universal-crawler/releases) 下最新的
`pachong-x.y.z.exe`，双击即用（单文件约 25 MB，Windows 10 / 11）。
同目录有 `SHA256.txt`，下载后可以核一下。

## 界面

工作台是左边站点目录、右边输入网址直接抓；抓完在同一页出结果表、分页和 CSV。

<p align="center">
  <img src="docs/screenshot-home.png" width="880" alt="工作台首页">
</p>

<p align="center">
  <img src="docs/screenshot-result.png" width="880" alt="抓取结果">
</p>

<sub>看不到图：GitHub 的图片域名（`raw.githubusercontent.com`、`camo.githubusercontent.com`）
在国内经常连不上，仓库里的 `docs/screenshot-*.png` 就是原图，能访问时可直开。</sub>

## 30 秒上手

1. 双击 exe
2. 粘贴网址 → 选页数 → 「开始抓取」
3. 表格出来 → 「下载 CSV」；想看分布，点左下角的「柱状」

需要 JS 的页面会自动开浏览器；如果渲染完还是空白，程序会去截**页面自己发的接口**。


## 能做什么

| 能力 | 说明 |
|---|---|
| 免配置识别 | 自动找重复结构、识别字段（标题 / 价格 / 时间 / 图片…），不写 XPath |
| 空壳页 | 先渲染；仍然空白就截页面自己的 JSON 接口（MSN、政府网都靠这条） |
| 批量抓取 | 一次 50 个网址，并发 1–5，**每站一个 CSV**，失败的互不影响 |
| 可视化 | 柱状 / 折线 / 饼图；**柱顶标数值**；**点柱子筛表格**；Top 12 自动合并「其他」 |
| 登录态 | 遇到登录墙给按钮：开窗口登录 → 关窗 → **自动继续抓**，不用再点重试 |
| 图片下载 | 整列下载、按地址去重、同一张图不同尺寸只下一次 |
| 适配器 | 识别一次存成 YAML，下次直接跑；也能用 CLI 定时采集 |
| 礼貌抓取 | 请求预算、429 冷却、同一站点串行、浏览器并发上限 |

## 可视化

- 控件说人话：**分类（横轴）/ 数值（纵轴）**；切到饼图自动变成扇区 / 占比
- 柱子顶部直接标数值，不用对着刻度估
- 标签悬停看完整值；长标题自动剥公共前缀、按宽度抽稀，不会糊成一片
- 时间列自动按天聚合，超过 30 天自动抽稀刻度
- **点一根柱子 → 表格只剩这一类**（顶部显示「只看 X = Y（170/371 条）」），再点取消
- 图表用全量数据，筛选只作用于表格——不会点一下就把图筛成一根柱子

## 实测

25 个不同类别的站点抽样：**19 个能抓（76%）**，失败的 6 个全部是站点侧：

| 站点 | 原因 |
|---|---|
| 京东搜索 | 跳转风控页 |
| 知乎热榜 | 登录墙 |
| 百度贴吧 | 人机验证 |
| 36氪 | WAF「安全检测」 |
| Stack Overflow | 403 |
| 维基百科 | 当前网络不可达 |

**没有一个失败是"认不出列表"。** 程序会明确告诉你是被拦了还是页面没有列表，
而不是让你对着"0 条"猜。

速度参考：静态站 0.4–2 秒（IT之家 364 条 / 0.4s）；需要浏览器的 3–20 秒；
空壳页截接口约 10 秒（MSN 19 条、政府网 1116 条）。

## 不做什么

- 不破解验证码，不伪造浏览器指纹，不轮换代理池
- 被拦就明说（风控 / 登录 / 403），给可操作的建议，不硬试
- 登录墙只做"你自己登录一次"，不做自动登录

## 数据在哪

| 路径 | 内容 |
|---|---|
| `out/*.csv` | 每次抓取一个文件 |
| `out/images/` | 下载的图片，按任务分目录 |
| `adapters/*.yaml` | 适配器配置 |
| `.browser/<域名>/` | 登录态（独立于你日常浏览器的配置目录） |
| `.state/` | 日志、会话时间戳、缓存索引 |

## 从源码运行

```bash
git clone https://github.com/iLi666578/universal-crawler.git
cd universal-crawler
start.bat                 # 自动建 .venv、装依赖、启动

# 或者手动
pip install -r requirements.txt
python api.py             # http://127.0.0.1:8000
```

打包成 exe（需要额外工具依赖）：

```bash
pip install -r requirements-tools.txt
python tools/build_exe.py
python tools/make_shortcut.py     # 可选：桌面快捷方式
```

改界面不用重新打包：在 exe 旁边放一个 `web/` 目录（内有 `index.html`），
它的优先级高于打包进去的那份。改样式、改文案，刷新窗口就能看到。

## 自检

不联网，几秒钟跑完；改完识别逻辑先跑这些：

```bash
python tools/probe_embedded.py        # 66 项：内嵌 JSON、JSON:API、嵌套卡片
python tools/probe_adapter.py         # 34 项：适配器、字段映射
python tools/probe_budget.py          # 13 项：请求预算、冷却
python tools/probe_blocked_rules.py   # 11 项：登录墙 / WAF / 误报
python tools/probe_session.py         # 13 项：登录态、待重登标记
```

## 接口

```
POST /api/discover         单站抓取  {url, pages, visible, images}
POST /api/batch            批量抓取  {urls[], concurrency}
GET  /api/jobs/{id}        进度与结果
GET  /api/jobs/{id}/rows   表格数据（limit / keyword / only_hits）
POST /api/session/login    打开登录窗口
```

## 说明

只用于抓取公开可访问的内容。请遵守目标站点的 robots 与服务条款、控制请求频率；
因使用产生的后果由使用者承担。

界面标题字用的是思源宋体 Heavy（SIL OFL 1.1），随程序一起分发，许可证见
`web/fonts/LICENSE.txt`。
