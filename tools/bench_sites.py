"""抽样实测：一批不同类型的真实站点，逐个跑通用抓取，统计成功率。

不是断言，是体检。改完识别逻辑后跑一遍，能看出"是不是只有京东能抓"。
每个站点单独起子进程，某个站卡住也不会拖垮整轮；失败若像网络问题，
会绕过本地代理再试一次，把"网络"和"爬虫"分开。

    python tools/bench_sites.py            # 全部
    python tools/bench_sites.py 新闻 电商   # 只跑名字里含这些词的

结果写到 .probe/bench_result.json（不进仓库）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

# (分类, 名称, 地址)
SITES = [
    ("新闻", "中华网新闻", "https://www.chinanews.com.cn/"),
    ("新闻", "澎湃新闻", "https://www.thepaper.cn/"),
    ("新闻", "腾讯新闻", "https://news.qq.com/"),
    ("新闻", "IT之家", "https://www.ithome.com/"),
    ("新闻", "36氪", "https://36kr.com/"),
    ("新闻", "汽车之家新闻", "https://www.autohome.com.cn/news/"),
    ("科技", "少数派", "https://sspai.com/"),
    ("科技", "开源中国", "https://www.oschina.net/news"),
    ("科技", "掘金", "https://juejin.cn/"),
    ("科技", "CSDN 博客", "https://blog.csdn.net/"),
    ("科技", "简书", "https://www.jianshu.com/"),
    ("电商", "京东搜索", "https://search.jd.com/Search?keyword=%E6%89%8B%E6%9C%BA"),
    ("电商", "什么值得买", "https://www.smzdm.com/"),
    ("社区", "B站热门", "https://www.bilibili.com/v/popular/all"),
    ("社区", "知乎热榜", "https://www.zhihu.com/hot"),
    ("社区", "虎扑步行街", "https://bbs.hupu.com/bxj"),
    ("社区", "百度贴吧", "https://tieba.baidu.com/index.html"),
    ("社区", "雪球", "https://xueqiu.com/"),
    ("博客", "阮一峰博客", "https://www.ruanyifeng.com/blog/"),
    ("文档", "Python 文档", "https://docs.python.org/3/"),
    ("政务", "中国政府网", "https://www.gov.cn/zhengce/zuixin/"),
    ("影视", "豆瓣 Top250", "https://movie.douban.com/top250"),
    ("百科", "维基百科", "https://zh.wikipedia.org/wiki/Wikipedia:%E9%A6%96%E9%A1%B5"),
    ("代码", "GitHub Trending", "https://github.com/trending"),
    ("问答", "Stack Overflow", "https://stackoverflow.com/questions"),
]

RUNNER = r"""
import json, sys, time
sys.path.insert(0, r"{root}")
from core.universal import crawl
url = sys.argv[1]
t = time.time()
r = crawl(url, max_pages=1)
print(json.dumps({{
    "ok": bool(r.get("ok")),
    "rows": len(r.get("rows") or []),
    "columns": r.get("columns") or [],
    "method": r.get("method"),
    "blocked": (r.get("blocked") or {{}}).get("kind"),
    "elapsed": round(time.time() - t, 1),
    "reason": (r.get("reason") or "")[:200],
}}, ensure_ascii=False))
"""

NETWORKISH = ("超时", "连不上", "抓不下来", "域名解析", "Connection", "Timeout")


def run(url: str, timeout: float = 100.0, no_proxy: bool = False) -> dict:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    env = dict(os.environ)
    if no_proxy:
        env["NO_PROXY"] = "*"
        env["no_proxy"] = "*"
    code = RUNNER.format(root=root.replace("\\", "\\\\"))
    try:
        out = subprocess.run(
            [sys.executable, "-c", code, url],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, env=env,
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "rows": 0, "columns": [], "method": "?",
                "elapsed": timeout, "reason": f"整站超时（>{timeout:.0f}s）"}
    for candidate in reversed((out.stdout or "").strip().splitlines()):
        if candidate.startswith("{"):
            try:
                return json.loads(candidate)
            except ValueError:
                pass
    return {"ok": False, "rows": 0, "columns": [], "method": "?",
            "elapsed": 0, "reason": (out.stderr or out.stdout or "无输出")[-200:]}


def main() -> int:
    wanted = [word for word in sys.argv[1:] if not word.startswith("-")]
    sites = [s for s in SITES if not wanted or any(w in s[0] + s[1] for w in wanted)]

    results = []
    for category, name, url in sites:
        started = time.time()
        res = run(url)
        if not res["ok"] and any(word in (res.get("reason") or "") for word in NETWORKISH):
            retry = run(url, no_proxy=True)
            if retry["ok"]:
                res, note = retry, "直连才通"
                res["note"] = note
            else:
                res["reason"] += " / 直连也不行"
        res.update({"category": category, "name": name, "url": url,
                    "wall": round(time.time() - started, 1)})
        results.append(res)
        cols = "/".join(res["columns"]) if res["columns"] else "-"
        print(f"[{'OK ' if res['ok'] else 'FAIL'}] {name:14s} 行数={res['rows']:<5d} "
              f"方式={str(res['method']):7s} 耗时={res['elapsed']:>5}s 列={cols}", flush=True)
        if not res["ok"]:
            print(f"        {res['reason'][:110]}", flush=True)

    ok = sum(1 for r in results if r["ok"])
    blocked = sum(1 for r in results if not r["ok"] and r.get("blocked"))
    print(f"\n成功 {ok}/{len(results)} = {ok / len(results):.0%}"
          f"（其中被站点拦截 {blocked} 个）")

    out_path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                            ".probe", "bench_result.json")
    os.makedirs(os.path.dirname(out_path), exist_ok=True)
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
