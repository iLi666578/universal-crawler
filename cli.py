#!/usr/bin/env python3
"""命令行入口。

    python cli.py list
    python cli.py preview adapters/val_qq_news.yaml
    python cli.py run adapters/val_qq_news.yaml --pages 2
"""

from __future__ import annotations

import argparse
import glob
import os
import sys
import unicodedata

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from core import preview, run
from core.adapter import Adapter
from core.paths import ADAPTER_DIR, ensure_user_files

ensure_user_files()


def _width(text: str) -> int:
    """终端里中文占两格，直接 ljust 会错位。"""
    return sum(2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text)


def _pad(text: str, width: int) -> str:
    return text + " " * max(0, width - _width(text))


def cmd_list(_args) -> int:
    files = [
        p
        for p in sorted(glob.glob(os.path.join(ADAPTER_DIR, "*.yaml")))
        if not os.path.basename(p).startswith("_")
    ]
    if not files:
        print("adapters/ 下还没有适配器")
        return 1

    print(f"{_pad('文件', 26)} {_pad('名称', 32)} {_pad('类型', 6)} 条目选择器")
    print("-" * 100)
    for path in files:
        name = os.path.basename(path)
        try:
            adapter = Adapter.load(path)
            print(
                f"{_pad(name, 26)} {_pad(adapter.name, 32)} "
                f"{_pad(adapter.kind, 6)} {adapter.items_expr}"
            )
        except Exception as exc:
            print(f"{_pad(name, 26)} [加载失败] {exc}")
    return 0


def cmd_preview(args) -> int:
    preview(args.adapter, rows=args.n)
    return 0


def cmd_run(args) -> int:
    run(
        args.adapter,
        pages=args.pages,
        out=args.out,
        use_dedupe=not args.no_dedupe,
        max_rows=args.limit,
        append=not args.overwrite,
    )
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="crawl",
        description="一个用 YAML 描述站点的轻量爬虫",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="示例：python cli.py run adapters/val_qq_news.yaml --pages 2",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_list = sub.add_parser("list", help="列出所有适配器")
    p_list.set_defaults(func=cmd_list)

    p_prev = sub.add_parser("preview", help="只抓第一页，打印前几条（调选择器用）")
    p_prev.add_argument("adapter")
    p_prev.add_argument("-n", type=int, default=3, help="打印条数，默认 3")
    p_prev.set_defaults(func=cmd_preview)

    p_run = sub.add_parser("run", help="执行采集")
    p_run.add_argument("adapter")
    p_run.add_argument("--pages", type=int, help="覆盖适配器里的页数")
    p_run.add_argument("--out", help="输出 CSV 路径")
    p_run.add_argument("--limit", type=int, help="最多写入多少条")
    p_run.add_argument("--no-dedupe", action="store_true", help="不去重，全量输出")
    p_run.add_argument("--overwrite", action="store_true", help="覆盖已有 CSV（默认追加）")
    p_run.set_defaults(func=cmd_run)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n已中断")
        return 130
    except FileNotFoundError as exc:
        print(f"找不到文件：{exc.filename}")
        return 1
    except Exception as exc:
        print(f"错误：{exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
