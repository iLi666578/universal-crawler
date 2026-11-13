"""任务执行器：翻页 → 取条目 → 映射 → 去重 → 落盘。

`on_progress` 用来把进度推给 Web 端，`collect` 决定要不要在内存里留一份结果。
CLI 两者都不需要，Web 两者都要。
"""

from __future__ import annotations

import os
import time
from typing import Callable

from .adapter import Adapter
from .blocked import diagnose as diagnose_response
from .fetch import Budget, FetchError, Fetcher, decode
from .paths import OUT_DIR, STATE_DIR
from .storage import Dedupe, LazyCsvSink

ProgressHook = Callable[[dict], None]

COLLECT_LIMIT = 5000

DEFAULT_STATE = os.path.join(STATE_DIR, "seen.db")

REQUEST_TAIL = 58


class _HtmlResponse:
    """render_html 返回的是字符串，而适配器要的是"像 requests 响应"的东西。"""

    status_code = 200
    headers = {"Content-Type": "text/html;charset=utf-8"}

    def __init__(self, text: str) -> None:
        self.content = text.encode("utf-8", errors="replace")


def _load(adapter: Adapter, fetcher: Fetcher, url: str, params: dict | None):
    """按适配器的要求取页面：默认直连，`render: true` 时先渲染。

    纯前端站点存成适配器后，直连只能拿到空壳，所以 yaml 里留了这一个开关。
    """
    if not adapter.render:
        return fetcher.get(url, params)

    from urllib.parse import urlencode

    from .universal import render_html

    target = url
    if params:
        target += ("&" if "?" in url else "?") + urlencode(params)
    html = render_html(target)
    if not html:
        raise FetchError("渲染失败：没取到页面内容")
    return _HtmlResponse(html)


def _request_label(url: str, params: dict | None, page_param: str | None = None) -> str:
    """把「这一页请求了哪个地址」压成一行。

    日志里光有「新增 0 条」看不出翻页有没有生效：如果三页地址一模一样，
    那是配置里没写分页；如果地址里的 start 从 0 走到 40，那就是站点内容
    本身没变。两种情况的处理方式完全不同，所以分页参数必须露出来。

    只留路径和分页参数，不铺整串 query——serviceId、tagids 这些每页都一样，
    列出来只会把关键信息挤到看不见的地方。完整地址走 title 悬浮。
    """
    clean = url.split("://", 1)[-1].split("?", 1)[0]
    if len(clean) > REQUEST_TAIL:
        clean = "…" + clean[-(REQUEST_TAIL - 1) :]

    if page_param and params and page_param in params:
        return f"{clean} · {page_param}={params[page_param]}"
    return clean


def run(
    adapter_path: str,
    pages: int | None = None,
    out: str | None = None,
    use_dedupe: bool = True,
    state_path: str | None = None,
    max_rows: int | None = None,
    append: bool = True,
    quiet: bool = False,
    on_progress: ProgressHook | None = None,
    collect: bool = True,
    budget_per_hour: int = 600,
) -> dict:
    adapter = Adapter.load(adapter_path)
    fieldnames = list(adapter.fields.keys())

    page_cfg = adapter.pagination
    total_pages = pages or int(page_cfg.get("pages", 1))

    if out is None:
        stem = os.path.splitext(os.path.basename(adapter_path))[0]
        out = os.path.join(OUT_DIR, f"{stem}.csv")
    if state_path is None:
        state_path = DEFAULT_STATE

    def emit(payload: dict) -> None:
        if on_progress is not None:
            try:
                on_progress(payload)
            except Exception:
                pass  # 进度回调不该弄挂任务

    if not quiet:
        print(f"适配器  {adapter.name}")
        print(f"接口    {adapter.url}")
        print(
            f"计划    {total_pages} 页 × 每页 "
            f"{adapter.params.get('limit', adapter.params.get('num', '?'))} 条"
        )
        print()

    emit({"phase": "start", "page": 0, "pages": total_pages,
          "parsed": 0, "added": 0, "written": 0, "total_seen": 0})

    fetcher = Fetcher(headers=adapter.headers, budget=Budget(per_hour=budget_per_hour))
    dedupe = Dedupe(state_path, namespace=adapter.name) if use_dedupe else None

    started = time.monotonic()
    written = 0
    seen_total = 0
    collected: list[dict] = []
    # 本次解析到的全部行（含被判为重复的），用来在界面上解释"为什么是空的"
    parsed_rows: list[dict] = []
    diagnosis: dict | None = None
    # 每页实际请求的地址，用来判断翻页有没有真的生效
    requests: list[str] = []
    # 本次运行自己的 key 集合：历史去重分不清"站点又给了同一批"和"我以前抓过"
    run_seen: set[str] = set()
    stalled_pages = 0
    # 每页的摘要。前端是轮询的，页面很快时中间几页的进度会被跳过，
    # 结束时拿这份补画日志，免得"设了 3 页只看到 2 行"
    page_log: list[dict] = []
    sink = LazyCsvSink(out, fieldnames, append=append)

    try:
        for index in range(total_pages):
            url = adapter.page_url(index)
            params = adapter.page_params(index)
            label = _request_label(url, params, adapter.page_param)
            requests.append(label)

            try:
                resp = _load(adapter, fetcher, url, params)
            except FetchError as exc:
                # 404 / 403 / 429 这些不该只丢一句"抓取失败"，
                # 得告诉用户是地址错了、被拦了，还是请求太密
                if diagnosis is None and exc.status:
                    diagnosis = diagnose_response(
                        exc.status, exc.body, adapter.kind, adapter.items_expr
                    )
                if not quiet:
                    print(f"  [{index + 1}/{total_pages}] 失败：{exc}")
                emit({"phase": "page_error", "page": index + 1, "pages": total_pages,
                      "error": str(exc), "written": written, "total_seen": seen_total})
                page_log.append(
                    {
                        "page": index + 1,
                        "parsed": 0,
                        "added": 0,
                        "request": label,
                        "url": url,
                        "error": str(exc),
                    }
                )
                if diagnosis and diagnosis.get("blocked"):
                    break
                continue
            except Exception as exc:  # 单页失败不该拖垮整个任务
                if not quiet:
                    print(f"  [{index + 1}/{total_pages}] 失败：{exc}")
                emit({"phase": "page_error", "page": index + 1, "pages": total_pages,
                      "error": str(exc), "written": written, "total_seen": seen_total})
                page_log.append(
                    {
                        "page": index + 1,
                        "parsed": 0,
                        "added": 0,
                        "request": label,
                        "url": url,
                        "error": str(exc),
                    }
                )
                continue

            try:
                items = adapter.iter_items(resp)
                parse_error = None
            except Exception as exc:
                # 最常见的原因是拿到的根本不是 JSON（风控页、登录页、404 页面）
                items, parse_error = [], exc

            # 第一页就一条都没有，才有必要判断原因。
            # 后面某页空掉是正常的——那通常就是到底了。
            if not items and seen_total == 0 and diagnosis is None:
                try:
                    body = decode(resp)
                except Exception:
                    body = ""
                diagnosis = diagnose_response(
                    resp.status_code, body, adapter.kind, adapter.items_expr
                )
                if diagnosis is None and parse_error is not None:
                    diagnosis = {
                        "kind": "parse_error",
                        "title": "返回内容解析失败",
                        "message": f"{type(parse_error).__name__}: {parse_error}",
                        "hint": "站点可能改了返回格式，或者这次拿到的是错误页。",
                        "blocked": False,
                        "evidence": "",
                    }

            added = 0
            page_fresh = 0
            for item in items:
                row = adapter.map_item(item)
                # 广告位、占位卡抽出来是空的：别写进表里凑一行空数据
                probe_keys = [k for k in ("标题", "链接") if k in row]
                if probe_keys and not any(row.get(k) for k in probe_keys):
                    continue
                key = row.get(adapter.key_field) if adapter.key_field else None
                seen_total += 1
                if collect and len(parsed_rows) < COLLECT_LIMIT:
                    parsed_rows.append(row)
                # 用本次运行的集合判断"这一页是不是又给了同一批东西"，
                # 历史去重库分不清这个——那里的重复可能来自上个月
                marker = None if key in (None, "", []) else str(key)
                if marker is None or marker not in run_seen:
                    page_fresh += 1
                    if marker is not None:
                        run_seen.add(marker)
                if dedupe and not dedupe.is_new(key):
                    continue
                sink.write(row)
                written += 1
                added += 1
                if collect and len(collected) < COLLECT_LIMIT:
                    collected.append(row)
                if max_rows and written >= max_rows:
                    break

            # 第 2 页起，解析到了东西但和前面的完全一样 → 这个站不认翻页参数
            if index > 0 and items and page_fresh == 0:
                stalled_pages += 1

            if not quiet:
                print(f"  [{index + 1}/{total_pages}] {len(items):>3} 条，新增 {added:<3} ← {label}")

            entry = {
                "page": index + 1,
                "parsed": len(items),
                "added": added,
                "request": label,
                "url": url,
                "fresh": page_fresh,
            }
            page_log.append(entry)
            emit({"phase": "page", "pages": total_pages, "written": written, "total_seen": seen_total, **entry})

            # 被拦住了就别继续翻页，翻也是白翻，还容易把封禁时间拉长
            if diagnosis and diagnosis.get("blocked") and not items:
                break

            if max_rows and written >= max_rows:
                break
    finally:
        sink.close()
        duplicate = dedupe.hits if dedupe else 0
        if dedupe:
            dedupe.close()

    elapsed = time.monotonic() - started
    result = {
        "adapter": adapter.name,
        "url": adapter.url,
        "out": out,
        "written": written,
        "seen": seen_total,
        "parsed": seen_total,
        "duplicate": duplicate,
        "elapsed": round(elapsed, 2),
        "columns": fieldnames,
        "rows": collected,
        "parsed_rows": parsed_rows,
        "blocked": diagnosis,
        "requests": requests,
        "budget": fetcher.budget.snapshot(),
        "page_log": page_log,
        "same_request": total_pages > 1 and len(requests) > 1 and len(set(requests)) == 1,
        "stalled_pages": stalled_pages,
    }

    emit(
        {
            "phase": "done",
            "written": written,
            "duplicate": duplicate,
            "parsed": seen_total,
            "elapsed": result["elapsed"],
        }
    )

    if not quiet:
        print()
        print(
            f"完成  解析 {seen_total} 条 / 新增 {written} 条 / 重复 {duplicate} 条 / 耗时 {elapsed:.2f}s"
        )
        if sink.appended is None:
            print(f"输出  {os.path.abspath(out)}（没有新数据，文件未改动）")
        else:
            mode = "追加" if sink.appended else "新建"
            print(f"输出  {os.path.abspath(out)}（{mode}写入）")
        if diagnosis:
            print(f"诊断  {diagnosis['title']}：{diagnosis['message']}")
        if result["same_request"]:
            print(f"注意  {len(requests)} 页请求的是同一个地址，翻页没有生效——检查 yaml 里的 pagination")
        elif stalled_pages:
            print(f"注意  有 {stalled_pages} 页抓到的内容和前面完全一样，站点可能不认翻页参数")
    return result


def preview(adapter_path: str, rows: int = 3) -> None:
    """只抓第一页、打印前几行，用来调选择器。"""
    adapter = Adapter.load(adapter_path)
    fetcher = Fetcher(headers=adapter.headers, budget=Budget(per_hour=budget_per_hour))
    resp = fetcher.get(adapter.page_url(0), adapter.page_params(0))
    items = adapter.iter_items(resp)

    print(f"命中 {len(items)} 个条目")
    if not items:
        print("没有命中任何条目，检查 source.items")
        return

    for item in items[:rows]:
        row = adapter.map_item(item)
        print("-" * 60)
        for key, value in row.items():
            text = str(value) if value is not None else "(空)"
            if len(text) > 70:
                text = text[:70] + "…"
            print(f"  {key:<14} {text}")
