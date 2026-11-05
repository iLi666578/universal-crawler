"""在真实站点上跑一遍自动识别，看命中率。

    python tools/probe_discover.py                      # 默认站点
    python tools/probe_discover.py https://xxx.com/     # 指定站点
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.discover import discover
from core.fetch import Fetcher, decode

DEFAULT_URLS = [
    "https://www.chinanews.com.cn/",
    "https://news.sina.com.cn/",
    "https://sspai.com/",
    "https://www.thepaper.cn/",
    "https://www.ithome.com/",
]


def main() -> None:
    urls = sys.argv[1:] or DEFAULT_URLS
    fetcher = Fetcher(delay=0.6, retries=2)

    for url in urls:
        print("=" * 72)
        print(url)
        try:
            resp = fetcher.get(url)
            html = decode(resp)
        except Exception as exc:
            print(f"  抓取失败：{exc}")
            continue

        result = discover(html, url, debug=True)

        for index, candidate in enumerate(result.get("candidates") or []):
            mark = "→" if index == 0 else " "
            print(
                f"  {mark} 候选 {candidate['score']:<6} {candidate['count']:>3} 条 "
                f"<{candidate['parent']}> {candidate['sample']!r}"
            )

        if not result.get("ok"):
            print(f"  未识别：{result.get('reason')}")
            continue

        print(f"  选择器 {result['items_selector']}")
        for name, spec in result["fields"].items():
            print(f"    {name:<4} {spec.get('sel')}  [{spec.get('attr')}]")


if __name__ == "__main__":
    main()
