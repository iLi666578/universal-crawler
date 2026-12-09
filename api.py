"""Web 服务：把 core 包成一个能点按钮的界面。

    python api.py            # http://127.0.0.1:8000

抓取是同步阻塞的，所以每次任务扔进线程跑，前端轮询进度。
以后要上多用户，把 JOBS 换成 Redis + 队列即可，接口不用动。
"""

from __future__ import annotations

import base64
import glob
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse

from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from core.adapter import Adapter
from core.images import (
    download as download_images,
    list_sets as image_sets,
    pick_column as pick_image_column,
    purge as purge_images,
    remove_set as remove_image_set,
    sweep_partials,
)
from core.keyword import HIT_COLUMNS, annotate, parse_keywords, public_row
from core.paths import ADAPTER_DIR, OUT_DIR, WEB_DIR, ensure_user_files
import re as _re
import yaml as _yaml
from core.runner import run as run_crawl
from core.session import (
    clear_session,
    health as session_health,
    login_window,
    record_health,
    cleanup_temp_profiles,
    open_login,
    profile_for_url,
    sessions,
    storage_report,
)
from core.storage import CsvSink
from core.discover import draft_from_config
from core.universal import crawl as crawl_url
from core.fetch import Budget

ensure_user_files()
# 上次运行遗留的浏览器临时配置一个几十上百 MB，启动时先清掉
try:
    cleanup_temp_profiles()
except Exception:
    pass
# 图片目录里被强杀留下的半截文件，界面上看不见，只能启动时扫掉
try:
    sweep_partials()
except Exception:
    pass

WEB_INDEX = os.path.join(WEB_DIR, "index.html")

app = FastAPI(title="crawl", version="0.6.0")

# 界面用到的静态资源（目前只有标题字体）。首页是直接把 index.html 读出来返回的，
# 没有这行的话 /fonts/... 会 404，标题会悄悄退回系统宋体。
_FONT_DIR = os.path.join(WEB_DIR, "fonts")
if os.path.isdir(_FONT_DIR):
    app.mount("/fonts", StaticFiles(directory=_FONT_DIR), name="fonts")

# 允许直接用 file:// 打开 index.html 调试，线上可以收紧
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

JOBS: dict[str, dict] = {}
_LOCK = threading.Lock()


class RunRequest(BaseModel):
    adapter: str
    pages: int | None = Field(default=None, ge=1, le=200)
    append: bool = True
    dedupe: bool = True
    images: bool = False
    image_limit: int | None = Field(default=None, ge=1, le=600)
    budget_per_hour: int = Field(default=600, ge=1, le=100000)


class DiscoverRequest(BaseModel):
    url: str
    pages: int = Field(default=1, ge=1, le=20)
    render: str = "auto"
    visible: bool = False
    images: bool = False
    image_limit: int | None = Field(default=None, ge=1, le=600)
    budget_per_hour: int = Field(default=600, ge=1, le=100000)


class BatchRequest(BaseModel):
    urls: list[str] = Field(min_length=1, max_length=50)
    pages: int = Field(default=1, ge=1, le=20)
    visible: bool = False
    images: bool = False
    image_limit: int | None = Field(default=None, ge=1, le=600)
    concurrency: int = Field(default=3, ge=1, le=5)
    budget_per_hour: int = Field(default=900, ge=1, le=100000)


class LoginRequest(BaseModel):
    url: str


def _normalize_url(raw: str) -> str:
    url = (raw or "").strip()
    if not url:
        raise HTTPException(status_code=400, detail="请填写网址")
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    return url


def _describe(info: dict) -> str:
    """把诊断结果拼成一句能直接展示的话。"""
    head = f"{info.get('title', '抓取没有拿到内容')}。{info.get('message', '')}".strip()
    hint = (info.get("hint") or "").strip()
    return f"{head} {hint}".strip()


def _adapter_path(name: str) -> str:
    """只接受 adapters/ 下的文件名，挡掉路径穿越。"""
    safe = os.path.basename(name)
    if safe != name or not safe.endswith(".yaml"):
        raise HTTPException(status_code=400, detail="非法的适配器名")
    path = os.path.join(ADAPTER_DIR, safe)
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail=f"适配器不存在：{safe}")
    return path


def _collect_images(
    rows: list[dict],
    columns: list[str],
    page_url: str,
    job_name: str,
    limit: int | None,
    hook,
) -> dict:
    """抓完之后把图片落到 out/images/。

    刻意排在表格和 CSV 都写好之后：图片是附加产物，下载慢或者部分失败
    都不该让用户拿不到表格。所以这里的任何异常都只反映在返回值里。
    """
    if not rows:
        return {"ok": False, "reason": "这次没有抓到数据，没有图可下"}

    column = pick_image_column(columns, rows)
    if not column:
        return {"ok": False, "reason": "表里没有装图片地址的列"}

    started = time.monotonic()
    try:
        # 先按全局水位线腾地方，别下到一半发现超配额
        purged = purge_images()
        if purged.get("removed"):
            print(f"    图片配额触发，先清了 {purged['removed']} 个旧目录")

        report = download_images(
            job_name,
            rows,
            column,
            columns=columns,
            page_url=page_url,
            limit=limit,
            on_progress=hook,
        )
    except Exception as exc:  # 图片失败不影响主任务
        return {"ok": False, "reason": f"{type(exc).__name__}: {exc}"}

    report["elapsed"] = round(time.monotonic() - started, 2)
    return report


def _worker(job_id: str, path: str, req: RunRequest) -> None:
    job = JOBS[job_id]
    job["status"] = "running"

    def hook(payload: dict) -> None:
        job["progress"] = payload

    try:
        result = run_crawl(
            path,
            pages=req.pages,
            append=req.append,
            use_dedupe=req.dedupe,
            quiet=True,
            on_progress=hook,
            collect=True,
            budget_per_hour=req.budget_per_hour,
        )
        job["rows"] = result.pop("rows", [])
        job["parsed_rows"] = result.pop("parsed_rows", [])
        job["result"] = result

        # 图片取自"本次解析到的全部行"，不是"新增行"。
        # 去重全命中时新增是 0，但图还是该下——用户要的是这一批的封面，
        # 不是"只有没见过的条目才配拥有图片"。
        image_source = job.get("parsed_rows") or job["rows"]
        if req.images and image_source:
            stem = os.path.splitext(os.path.basename(result.get("out") or "images"))[0]
            stamp = time.strftime("%Y%m%d-%H%M%S")
            job["result"]["images"] = _collect_images(
                image_source,
                result.get("columns") or [],
                result.get("url") or "",
                f"{stem}_{stamp}",
                req.image_limit,
                hook,
            )

        blocked = result.get("blocked")
        if blocked and not result.get("written"):
            # 明确被拦、或者接口取不到东西，就不能显示"完成"——
            # 空白表格配上 100% 进度条是最误导人的状态
            job["blocked"] = blocked
            job["error"] = _describe(blocked)
            job["status"] = "error"
        else:
            job["status"] = "done"
    except PermissionError as exc:
        job["error"] = (
            f"文件被占用，写不进去：{exc.filename}。"
            "关掉正在预览这个 CSV 的窗口，再点一次采集。"
        )
        job["status"] = "error"
    except Exception as exc:
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["status"] = "error"
    finally:
        job["finished_at"] = time.time()


@app.get("/", response_class=HTMLResponse)
def index() -> HTMLResponse:
    if not os.path.exists(WEB_INDEX):
        raise HTTPException(status_code=500, detail="web/index.html 缺失")
    with open(WEB_INDEX, encoding="utf-8") as fh:
        return HTMLResponse(fh.read())


@app.get("/api/health")
def health() -> dict:
    return {"ok": True, "version": app.version, "adapters": len(_scan_adapters())}


def _scan_adapters() -> list[dict]:
    items: list[dict] = []
    for path in sorted(glob.glob(os.path.join(ADAPTER_DIR, "*.yaml"))):
        filename = os.path.basename(path)
        if filename.startswith("_"):
            continue
        try:
            adapter = Adapter.load(path)
        except Exception as exc:
            items.append({"file": filename, "name": filename, "error": str(exc)})
            continue
        pages = adapter.pagination.get("pages", 1)
        items.append(
            {
                "file": filename,
                "name": adapter.name,
                "url": adapter.url,
                "kind": adapter.kind,
                "items": adapter.items_expr,
                "fields": list(adapter.fields.keys()),
                "pages": int(pages),
                "per_page": adapter.params.get("limit") or adapter.params.get("num"),
                "key": adapter.key_field,
            }
        )
    return items


@app.get("/api/adapters")
def list_adapters() -> dict:
    return {"adapters": _scan_adapters()}


class AdapterDraft(BaseModel):
    name: str
    url: str
    kind: str = "html"
    items: str = ""
    base_url: str = ""
    key: str = ""
    fields: dict[str, dict] = {}
    render: bool = False


def _safe_adapter_name(host: str) -> str:
    stem = _re.sub(r"[^a-z0-9._-]+", "-", (host or "site").lower()).strip("-._") or "site"
    candidate = f"{stem}.yaml"
    index = 2
    while os.path.exists(os.path.join(ADAPTER_DIR, candidate)):
        candidate = f"{stem}-{index}.yaml"
        index += 1
    return candidate


@app.post("/api/adapters")
def save_adapter(draft: AdapterDraft) -> dict:
    """把一次通用抓取的结果固化成 yaml，下次直接按配置跑，不用再猜。"""
    from urllib.parse import urlparse

    if not draft.url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="source.url 必须是完整地址")
    if draft.kind not in ("html", "json", "embedded", "js"):
        raise HTTPException(status_code=400, detail=f"不认识的来源类型：{draft.kind}")
    if not draft.fields:
        raise HTTPException(status_code=400, detail="没有字段，存成适配器也没法用")

    for name, spec in draft.fields.items():
        if not isinstance(spec, dict):
            raise HTTPException(status_code=400, detail=f"字段「{name}」的规则不是对象")
        if draft.kind == "html":
            if not spec.get("sel"):
                raise HTTPException(status_code=400, detail=f"字段「{name}」缺少选择器")
        elif not spec.get("path"):
            raise HTTPException(status_code=400, detail=f"字段「{name}」缺少 path")

    source = {"type": draft.kind, "url": draft.url, "items": draft.items}
    if draft.base_url:
        source["base_url"] = draft.base_url
    if draft.render:
        source["render"] = True

    cfg = {
        "name": draft.name or "未命名站点",
        "source": source,
        "key": draft.key or next(iter(draft.fields), ""),
        "fields": draft.fields,
    }

    filename = _safe_adapter_name(urlparse(draft.url).netloc)
    path = os.path.join(ADAPTER_DIR, filename)
    os.makedirs(ADAPTER_DIR, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("# 由「通用抓取」保存，" + time.strftime("%Y-%m-%d %H:%M") + "\n")
        fh.write("# 站点改版后选择器可能要跟着改；改坏了删掉重存一份即可\n")
        _yaml.safe_dump(cfg, fh, allow_unicode=True, sort_keys=False, width=100)

    # 立刻回读校验：写坏的 yaml 不该等到下次运行时才暴露
    try:
        Adapter.load(path)
    except Exception as exc:
        os.remove(path)
        raise HTTPException(status_code=400, detail=f"存出来的配置跑不起来：{exc}") from exc

    return {"ok": True, "file": filename, "name": cfg["name"], "kind": draft.kind}


def _adapter_path(filename: str) -> str:
    """把文件名交给 core 校验，再翻译成 HTTP 错误。"""
    from core.adapter import resolve_adapter_file

    try:
        return resolve_adapter_file(filename)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/adapters/{filename}")
def delete_adapter(filename: str) -> dict:
    """删掉一个适配器。

    「存为适配器」是按结果一键落盘的，很容易手滑点错；不给删除入口的话，
    错的文件会一直挂在侧栏，还会在重名时把后面的存成 -2、-3。
    只删配置本身，抓到的 CSV 和图片不动。
    """
    path = _adapter_path(filename)
    if not os.path.isfile(path):
        raise HTTPException(status_code=404, detail=f"没有这个适配器：{filename}")
    try:
        os.remove(path)
    except OSError as exc:
        # 被别的程序占着（编辑器、杀毒扫描）时说清楚，别返回一个干巴巴的 500
        raise HTTPException(status_code=400, detail=f"删不掉：{exc.strerror or exc}") from exc
    return {"ok": True, "file": os.path.basename(path), "remaining": len(_scan_adapters())}


@app.post("/api/jobs")
def create_job(req: RunRequest) -> dict:
    path = _adapter_path(req.adapter)
    job_id = uuid.uuid4().hex[:12]
    with _LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "kind": "adapter",
            "adapter": os.path.basename(path),
            "status": "queued",
            "progress": {},
            "result": None,
            "rows": [],
            "error": None,
            "started_at": time.time(),
        }
    threading.Thread(target=_worker, args=(job_id, path, req), daemon=True).start()
    return {"job_id": job_id}


def _universal_worker(job_id: str, req: DiscoverRequest, budget: Budget | None = None) -> None:
    """通用抓取：给个网址，自动识别列表，结果同样落成 CSV。"""
    job = JOBS[job_id]
    job["status"] = "running"

    def hook(payload: dict) -> None:
        job["progress"] = payload

    try:
        result = crawl_url(
            req.url,
            max_pages=req.pages,
            render=req.render,
            visible=req.visible,
            on_progress=hook,
            budget_per_hour=req.budget_per_hour,
            budget=budget,
        )

        if not result.get("ok"):
            blocked = result.get("blocked")
            job["blocked"] = blocked
            job["error"] = result.get("reason") or "没能从页面上识别出列表"
            job["status"] = "error"
            # 记一笔"这个站需要登录"，界面上就能标出来，而不是让用户自己记
            record_health(req.url, need_login=bool(blocked and blocked.get("kind") == "login"))
            return

        record_health(req.url, ok=True)

        rows = result["rows"]
        columns = result["columns"]
        host = urlparse(req.url).netloc.replace(":", "_") or "site"
        stamp = time.strftime("%Y%m%d-%H%M%S")
        out_path = os.path.join(OUT_DIR, f"{host}_{stamp}.csv")

        if rows and columns:
            sink = CsvSink(out_path, columns, append=False)
            for row in rows:
                sink.write(row)
            sink.close()

        job["rows"] = rows
        job["result"] = {
            "adapter": result["config"]["name"],
            "url": req.url,
            "method": result["method"],
            "logged_in": result.get("logged_in", False),
            "visible": req.visible,
            "score": result["score"],
            "items_selector": result["items_selector"],
            "columns": columns,
            "written": len(rows),
            "requested_pages": result.get("requested_pages", 1),
            "pages": result.get("pages", 1),
            "stopped_reason": result.get("stopped_reason"),
            "out": out_path if rows else None,
            "elapsed": round(time.time() - job["started_at"], 2),
            # 这一次用了多少次请求：批量抓时这是判断"会不会被限流"的唯一依据
            "budget": result.get("budget") or {},
            # 论坛接口那种"摊平后的行"没法用现有 jsonpath 表达，先不给草稿：
            # 存下来也跑不通，不如让按钮直接禁用
            "adapter_draft": draft_from_config(result["config"], result.get("method", "http"))
            if result.get("adapter_savable", True) else None,
            "adapter_note": result.get("adapter_note") or "",
        }

        # 图片目录和 CSV 同名，用户能直接对上"这份表配的是哪批图"
        if req.images and rows:
            job_name = os.path.splitext(os.path.basename(out_path))[0]
            job["result"]["images"] = _collect_images(
                rows, columns, req.url, job_name, req.image_limit, hook
            )

        job["status"] = "done"
    except Exception as exc:
        job["error"] = f"{type(exc).__name__}: {exc}"
        job["status"] = "error"
    finally:
        job["finished_at"] = time.time()


@app.post("/api/session/login")
def session_login(req: LoginRequest) -> dict:
    """打开一个可见浏览器窗口，让用户自己登录。"""
    url = _normalize_url(req.url)
    return open_login(url)


@app.get("/api/session/wait")
def session_wait(url: str) -> dict:
    """登录窗口关了吗？界面轮询这个，关了就自动把刚才的任务重跑一遍。"""
    return login_window(_normalize_url(url))


@app.get("/api/sessions")
def list_sessions() -> dict:
    return {"sessions": sessions()}


@app.get("/api/session/check")
def check_session(url: str) -> dict:
    normalized = _normalize_url(url)
    profile = profile_for_url(normalized)
    return {"url": normalized, "logged_in": bool(profile)}


@app.delete("/api/session/{name}")
def remove_session(name: str) -> dict:
    try:
        return clear_session(name)
    except Exception as exc:  # 删目录失败不该变成 500
        return {"ok": False, "message": f"清理失败：{type(exc).__name__}: {exc}"}


@app.get("/api/storage")
def get_storage() -> dict:
    report = storage_report()
    return report


class CleanRequest(BaseModel):
    target: str = Field(default="temp", pattern="^(temp|images|all)$")


@app.post("/api/storage/clean")
def clean_storage(req: CleanRequest | None = None) -> dict:
    """清理缓存。

    默认只清临时浏览器配置——那是真正的空间黑洞，删了也不心疼。
    图片要用户明确指定才删：那是他们主动要的产物，不该被一次
    "清一下缓存"顺手带走。
    """
    target = (req.target if req else "temp") or "temp"

    freed = 0
    removed = 0
    if target in ("temp", "all"):
        result = cleanup_temp_profiles()
        freed += result.get("freed", 0)
        removed += result.get("removed", 0)

    if target in ("images", "all"):
        for item in image_sets():
            outcome = remove_image_set(item["name"])
            if outcome.get("ok"):
                freed += outcome.get("freed", 0)
                removed += 1

    return {
        "freed": freed,
        "removed": removed,
        "target": target,
        "report": storage_report(),
    }


@app.get("/api/images")
def get_images() -> dict:
    """图片目录清单：每个任务一组，能整块删。"""
    sets = image_sets()
    return {
        "sets": sets,
        "total": sum(s["bytes"] for s in sets),
        "count": len(sets),
    }


@app.delete("/api/images/{name}")
def delete_images(name: str) -> dict:
    outcome = remove_image_set(name)
    outcome["report"] = storage_report()
    return outcome


class OpenRequest(BaseModel):
    name: str


@app.post("/api/images/open")
def open_images_folder(req: OpenRequest) -> dict:
    """在资源管理器里打开图片目录。

    桌面版里这个是刚需：用户看到"已存 40 张"，下一步就是想去看看
    到底下下来什么，而不是自己去 C 盘翻路径。
    """
    from core.images import dir_path

    folder = dir_path(req.name)
    if not os.path.isdir(folder):
        raise HTTPException(status_code=404, detail="目录不存在，可能已被清理")
    try:
        if hasattr(os, "startfile"):
            os.startfile(folder)  # noqa: S606 - 只传本程序自己创建的目录
        else:
            raise HTTPException(status_code=400, detail="当前系统不支持直接打开目录")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"打开失败：{exc}")
    return {"ok": True, "path": folder}


def _new_discover_job(req: DiscoverRequest, budget: Budget | None = None) -> str:
    """建一个通用抓取任务并开跑，返回 job_id。批量抓取也走这里。"""
    job_id = uuid.uuid4().hex[:12]
    with _LOCK:
        JOBS[job_id] = {
            "id": job_id,
            "kind": "universal",
            "adapter": urlparse(req.url).netloc,
            "status": "queued",
            "progress": {},
            "result": None,
            "rows": [],
            "error": None,
            "started_at": time.time(),
        }
    threading.Thread(target=_universal_worker, args=(job_id, req, budget), daemon=True).start()
    return job_id


BATCHES: dict[str, dict] = {}
_HOST_LOCKS: dict[str, threading.Lock] = {}
_HOST_GUARD = threading.Lock()


def _host_lock(host: str) -> threading.Lock:
    with _HOST_GUARD:
        return _HOST_LOCKS.setdefault(host, threading.Lock())


def _batch_worker(batch_id: str, req: BatchRequest) -> None:
    """按并发数跑一批网址；同一站点串行，避免自己把自己挤掉。

    浏览器名额另有闸门（`cdp.browser_slot`，默认同时 3 个），所以就算把并发
    调到 5，真正开浏览器的任务也会排队——宁可慢一点，也别一次开五个 Edge。
    """
    batch = BATCHES[batch_id]
    budget = Budget(per_hour=req.budget_per_hour)

    def run_item(item: dict) -> None:
        if item.get("invalid"):
            item["status"] = "error"
            item["error"] = "网址格式不对"
            return
        host = item["host"]
        with _host_lock(host):
            item["status"] = "running"
            item["started"] = time.time()
            job_id = _new_discover_job(
                DiscoverRequest(
                    url=item["url"],
                    pages=req.pages,
                    visible=req.visible,
                    images=req.images,
                    image_limit=req.image_limit,
                    budget_per_hour=req.budget_per_hour,
                ),
                budget=budget,
            )
            item["job_id"] = job_id
            while True:
                job = JOBS.get(job_id) or {}
                if job.get("status") in ("done", "error"):
                    break
                time.sleep(0.4)
            item["status"] = job.get("status") or "error"
            item["rows"] = len(job.get("rows") or [])
            item["out"] = (job.get("result") or {}).get("out")
            item["error"] = job.get("error")
            item["blocked"] = (job.get("blocked") or {}).get("kind")
            item["elapsed"] = round(time.time() - item["started"], 1)

    with ThreadPoolExecutor(max_workers=req.concurrency) as pool:
        list(pool.map(run_item, batch["items"]))
    batch["status"] = "done"
    batch["finished_at"] = time.time()


@app.post("/api/batch")
def create_batch(req: BatchRequest) -> dict:
    items: list[dict] = []
    seen: set[str] = set()
    for raw in req.urls:
        text = (raw or "").strip()
        if not text:
            continue
        try:
            url = _normalize_url(text)
        except HTTPException:
            items.append({"url": text, "host": text[:40], "invalid": True,
                          "status": "error", "error": "网址格式不对"})
            continue
        if url in seen:
            continue
        seen.add(url)
        items.append({
            "url": url, "host": urlparse(url).netloc or url[:40],
            "status": "queued", "job_id": None, "rows": 0,
            "out": None, "error": None, "blocked": None, "elapsed": None,
        })
    if not items:
        raise HTTPException(status_code=400, detail="没有有效的网址")

    batch_id = uuid.uuid4().hex[:12]
    BATCHES[batch_id] = {
        "id": batch_id,
        "status": "running",
        "concurrency": req.concurrency,
        "started_at": time.time(),
        "items": items,
    }
    # 只留最近 20 批，别让进程里的字典越攒越大
    if len(BATCHES) >= 20:
        oldest = min(BATCHES, key=lambda key: BATCHES[key].get("started_at", 0))
        BATCHES.pop(oldest, None)

    threading.Thread(target=_batch_worker, args=(batch_id, req), daemon=True).start()
    return {"batch_id": batch_id, "total": len(items)}


@app.get("/api/batch/{batch_id}")
def get_batch(batch_id: str) -> dict:
    batch = BATCHES.get(batch_id)
    if not batch:
        raise HTTPException(status_code=404, detail="没有这个批量任务")
    items = batch["items"]
    done = sum(1 for item in items if item["status"] in ("done", "error"))
    return {**batch, "done": done, "total": len(items)}


@app.post("/api/discover")
def create_discover_job(req: DiscoverRequest) -> dict:
    req.url = _normalize_url(req.url)
    return {"job_id": _new_discover_job(req)}


@app.get("/api/jobs/{job_id}")
def get_job(job_id: str) -> dict:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return {
        "id": job["id"],
        "kind": job.get("kind", "adapter"),
        "status": job["status"],
        "progress": job["progress"],
        "result": job["result"],
        "blocked": job.get("blocked"),
        "error": job["error"],
        "row_count": len(job["rows"]),
    }


@app.get("/api/jobs/{job_id}/rows")
def get_rows(
    job_id: str,
    offset: int = 0,
    limit: int = 500,
    scope: str = "new",
    keyword: str = "",
    mode: str = "any",
    only_hits: int = 0,
) -> dict:
    """scope=new 只给本次新增的行（CSV 里真实写进去的内容）；
    scope=run 给本次解析到的全部行，包含被判为重复的。

    为什么需要后者：去重全部命中时，"新增 0 条"会让界面只剩表头，
    看着像抓失败了。用户想看的其实是"我这次到底抓到了什么"。

    keyword 只作用于这个查询，不触发重新抓取。抓到的行全量保留在 job 里，
    换个词重新请求即可；CSV 也始终是抓取时的全量，不受关键词影响。
    """
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    rows = job["rows"] if scope != "run" else (job.get("parsed_rows") or job["rows"])
    limit = max(1, min(limit, 2000))
    base_columns = list(job["result"]["columns"]) if job.get("result") else []
    parsed_total = len(rows)
    words = parse_keywords(keyword)
    label = "run" if scope == "run" else "new"

    common = {
        "offset": offset,
        "parsed_total": parsed_total,
        "scope": label,
    }

    if not words:
        return {
            **common,
            "total": parsed_total,
            "hit_count": None,
            "keyword": "",
            "columns": base_columns,
            "rows": [public_row(r) for r in rows[offset : offset + limit]],
        }

    if mode not in ("any", "all"):
        mode = "any"

    hits = 0
    out: list[dict] = []
    for row in rows:
        info = annotate(row, words, mode)
        if info:
            hits += 1
            merged = public_row(row)
            merged.update(info)
            out.append(merged)
        elif not only_hits:
            out.append(public_row(row))

    return {
        **common,
        "total": len(out),
        "hit_count": hits,
        "keyword": " ".join(words),
        "columns": base_columns + list(HIT_COLUMNS),
        "rows": out[offset : offset + limit],
    }


@app.get("/api/jobs/{job_id}/csv")
def download_csv(job_id: str) -> FileResponse:
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    result = job.get("result")
    if not result:
        raise HTTPException(status_code=409, detail="任务还没有产出")
    if not result.get("written", 0):
        # 文件里是历史数据，直接给用户会让他以为"这次抓到了这些"
        raise HTTPException(
            status_code=404,
            detail="这次没有新增数据，CSV 没有写入任何行（之前抓的内容仍在 out/ 目录）",
        )
    if not result.get("out"):
        raise HTTPException(status_code=404, detail="这次没有抓到数据，没有可下载的文件")
    path = os.path.abspath(result["out"])
    if not os.path.exists(path):
        raise HTTPException(status_code=404, detail="文件已被移动或删除")
    return FileResponse(path, media_type="text/csv", filename=os.path.basename(path))


class ExportPayload(BaseModel):
    name: str = Field(default="chart.png", max_length=160)
    data: str = Field(max_length=40_000_000)


@app.post("/api/export")
def save_export(payload: ExportPayload) -> dict:
    """把前端画好的图存到 out/，返回实际路径。

    为什么不直接用浏览器的 `<a download>`：桌面版套的是 WebView2，
    宿主对 Blob 下载经常不弹框也不落盘，按钮点下去像没反应。
    统一存到 out/ 再由界面报路径，两种宿主都可靠。
    """
    raw = payload.data.strip()
    mime = ""
    if raw.startswith("data:"):
        head, _, raw = raw.partition(",")
        hit = re.search(r"data:([\w/+.-]+)", head)
        mime = hit.group(1) if hit else ""

    ext = ".svg" if "svg" in mime else ".png"
    name = os.path.basename(payload.name or "chart")
    name = re.sub(r'[\\/:*?"<>|\r\n]', "_", name).strip() or "chart"
    if os.path.splitext(name)[1].lower() not in (".png", ".svg"):
        name += ext

    try:
        blob = base64.b64decode(raw, validate=True)
    except Exception:
        raise HTTPException(status_code=400, detail="图片数据不合法，请重试")
    if not blob:
        raise HTTPException(status_code=400, detail="图片数据为空")
    if len(blob) > 20 * 1024 * 1024:
        raise HTTPException(status_code=413, detail="图片超过 20 MB，换个尺寸再导出")

    os.makedirs(OUT_DIR, exist_ok=True)
    path = os.path.join(OUT_DIR, name)
    with open(path, "wb") as fh:
        fh.write(blob)
    return {"ok": True, "path": "out/" + name, "size": len(blob)}


if __name__ == "__main__":
    import uvicorn

    # 端口被占时能换个再起，跑冒烟测试也不用改代码
    port = int(os.environ.get("CRAWL_PORT", "8000"))
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
