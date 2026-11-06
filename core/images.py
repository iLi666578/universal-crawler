"""图片落盘：边下边写、一任务一目录、有配额也有清理。

这个模块存在的理由不是"下载"本身，而是三件事必须同时成立，
否则功能就是个负担：

1. **内存不随图片体积涨**。一律 `iter_content(64KB)` 边收边写文件，
   绝不用 `resp.content`。一张 12MB 的图整张读进内存，4 并发就是 48MB，
   碰上几张大图能让进程顶到几百 MB——用户说的"内存要处理好"指的就是这个。
2. **每个任务一个目录，能整块删**。文件名散落在 out/ 里，三个月后没人
   敢动任何一个。按任务分目录，清理就是删一个文件夹。
3. **全局有水位线**。超过上限按最老的删到 80%，不然磁盘会自己满掉。

存储布局：

    out/images/<站点>_<时间戳>/
        index.json          清单（来源、列名、每张图的大小与状态）
        0001_标题.jpg
        0002_标题.webp
"""

from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Callable, Iterable

import requests

from .fetch import DEFAULT_UA
from .paths import OUT_DIR

IMAGES_DIR = os.path.join(OUT_DIR, "images")

# 单张上限。超过就放弃——那多半是原图或者压缩包伪装成图片，
# 不是用户想看的封面。
MAX_FILE = 15 * 1024 * 1024

# 单任务天花板。用户勾"下载图片"时想的是"看看这些图长什么样"，
# 不是"归档整个图库"。真需要全量，自己去目录里翻 URL。
MAX_COUNT = 600
MAX_BYTES = 300 * 1024 * 1024

# 全部图片目录的总配额。超了按最老的删到 80%。
GLOBAL_MAX = 2 * 1024 * 1024 * 1024

POOL = 4
CHUNK = 64 * 1024

# 目录里哪些文件算"一张图"。用来把 index.json 从张数里排掉。
IMG_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif", ".bmp", ".svg")

IMAGE_HINTS = ("图片", "image", "img", "cover", "thumb", "poster", "pic", "photo")

# SVG 不在名单里：它能内嵌脚本，存下来用户双击打开是实打实的风险，
# 而封面图里几乎见不到。
_EXT_BY_TYPE = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
    "image/avif": ".avif",
    "image/bmp": ".bmp",
}

_IMG_EXT = re.compile(r"\.(jpe?g|png|webp|gif|avif|bmp)(?:[?#]|$)", re.I)
_NAME_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]')

# 这些 query 只是同一张图的不同尺寸，去重时忽略
_SIZE_PARAMS = {
    "w", "h", "width", "height", "size", "quality", "q",
    "resize", "fit", "crop", "dpr", "scale", "x-oss-process",
}

_local = threading.local()


class _TooBig(Exception):
    pass


# ---------------------------------------------------------------- 列识别


def pick_column(columns: Iterable[str], rows: list[dict]) -> str | None:
    """找哪一列装的是图片地址。

    先看列名再用实际值验证："图片说明"这种列也命中列名，里面装的却是文字。
    列名没线索时退到值判断——有些适配器把封面叫 `cover_url`、`pic`。
    """
    cols = [str(c) for c in (columns or [])]
    if not cols:
        return None
    sample = rows[:20]

    def is_url(value) -> bool:
        text = str(value or "").strip()
        return text.startswith("http") and len(text) > 12

    def url_ratio(col: str) -> float:
        vals = [r.get(col) for r in sample if r.get(col)]
        if not vals:
            return 0.0
        return sum(1 for v in vals if is_url(v)) / len(vals)

    for col in cols:
        if any(h in col.lower() for h in IMAGE_HINTS) and url_ratio(col) >= 0.5:
            return col

    for col in cols:
        vals = [str(r.get(col) or "") for r in sample]
        if not vals:
            continue
        hits = sum(1 for v in vals if _IMG_EXT.search(v))
        if hits / len(vals) >= 0.5:
            return col
    return None


def pick_title_column(columns: Iterable[str], exclude: str | None) -> str | None:
    for col in columns or []:
        if col == exclude:
            continue
        low = str(col).lower()
        if any(h in low for h in ("标题", "title", "name", "名称", "商品", "型号")):
            return col
    return None


# ---------------------------------------------------------------- 小工具


def safe_name(raw: str) -> str:
    """任务名要当目录名用，必须挡住穿越和非法字符。"""
    name = _NAME_BAD.sub("_", str(raw or "")).strip(" .")
    name = name.replace("..", "_")
    return name[:60] or "images"


def _dedupe_key(url: str) -> str:
    """忽略尺寸参数的同图判定。

    CDN 常给同一张图出 ?w=200 / ?w=800 多个版本，按完整 URL 去重会存成
    一堆看起来一模一样的文件，翻的时候完全分不清哪张是哪张。
    """
    base, _, query = url.partition("?")
    if not query:
        return base
    keep = []
    for part in query.split("&"):
        key = part.split("=", 1)[0].lower()
        if key and key not in _SIZE_PARAMS:
            keep.append(part)
    return base + ("?" + "&".join(keep) if keep else "")


def _slug(text: str, limit: int = 40) -> str:
    text = _NAME_BAD.sub("", str(text or ""))
    text = re.sub(r"\s+", " ", text).strip(" .")
    return text[:limit].rstrip(" .") if len(text) > limit else text


def _title_of(row: dict, column: str, columns: list[str]) -> str:
    col = pick_title_column(columns, column)
    if col and row.get(col):
        return str(row[col])
    for c in columns:
        if c != column and row.get(c):
            return str(row[c])
    return ""


def _session(referer: str) -> requests.Session:
    """每个线程一个 session。requests.Session 的连接池是线程安全的，
    但 headers 不是，共用一份会互相踩。"""
    sess = getattr(_local, "session", None)
    if sess is None:
        sess = requests.Session()
        sess.headers.update(
            {
                "User-Agent": DEFAULT_UA,
                "Accept": "image/avif,image/webp,image/*,*/*;q=0.8",
                "Accept-Language": "zh-CN,zh;q=0.9",
                # 图床普遍防盗链，缺 Referer 直接 403，会被误当成"被反爬"
                "Referer": referer,
            }
        )
        _local.session = sess
    return sess


def _ext_for(url: str, ctype: str) -> str:
    ext = _EXT_BY_TYPE.get(ctype)
    if ext:
        return ext
    hit = _IMG_EXT.search(url)
    if hit:
        return "." + hit.group(1).lower()
    return ".jpg"


# ---------------------------------------------------------------- 下载


def _fetch_one(url: str, base: str, referer: str, budget: dict, lock: threading.Lock) -> dict:
    """下一张。返回 {status, file?, bytes?, reason?}，从不抛给上层。"""
    key = _dedupe_key(url)
    with lock:
        if key in budget["seen"]:
            return {"status": "dup"}
        budget["seen"].add(key)

    part = base + ".part"
    try:
        with _session(referer).get(url, stream=True, timeout=(6, 20)) as resp:
            if resp.status_code >= 400:
                return {"status": "fail", "reason": f"HTTP {resp.status_code}"}

            ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype and not ctype.startswith("image/"):
                # 防盗链常返回一个 HTML 提示页，扩展名却是 .jpg
                return {"status": "fail", "reason": f"不是图片（{ctype or '无类型'}）"}

            declared = (resp.headers.get("Content-Length") or "").strip()
            if declared.isdigit() and int(declared) > MAX_FILE:
                return {"status": "fail", "reason": "超过单张上限"}

            size = 0
            with open(part, "wb") as fh:
                for chunk in resp.iter_content(CHUNK):
                    if not chunk:
                        continue
                    size += len(chunk)
                    if size > MAX_FILE:
                        raise _TooBig("超过单张上限")
                    fh.write(chunk)

        if size == 0:
            return {"status": "fail", "reason": "空文件"}

        final = base + _ext_for(url, ctype)
        os.replace(part, final)
        return {"status": "ok", "file": os.path.basename(final), "bytes": size}

    except _TooBig as exc:
        return {"status": "fail", "reason": str(exc)}
    except requests.Timeout:
        return {"status": "fail", "reason": "超时"}
    except Exception as exc:
        return {"status": "fail", "reason": f"{type(exc).__name__}"}
    finally:
        # 任何失败路径都不留半个文件——.part 攒多了会被当成缓存泄漏
        if os.path.exists(part):
            try:
                os.remove(part)
            except OSError:
                pass


def download(
    job_name: str,
    rows: list[dict],
    column: str,
    columns: list[str] | None = None,
    page_url: str = "",
    limit: int | None = None,
    max_bytes: int | None = None,
    on_progress: Callable[[dict], None] | None = None,
) -> dict:
    """把一列图片地址落到 out/images/<job_name>/。"""
    name = safe_name(job_name)
    folder = os.path.join(IMAGES_DIR, name)
    cap_count = max(1, int(limit or MAX_COUNT))
    cap_bytes = max(1, int(max_bytes or MAX_BYTES))
    columns = [str(c) for c in (columns or [])]

    referer = page_url if page_url.startswith("http") else "https://www.google.com/"

    # 清单在同一次遍历里建好：先规划再下载，用户才知道总共有多少张
    plan: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    duplicate = 0
    hit_cap = False
    for index, row in enumerate(rows, 1):
        raw = str(row.get(column) or "").strip()
        if not raw.startswith("http"):
            continue
        key = _dedupe_key(raw)
        if key in seen:
            duplicate += 1
            continue
        seen.add(key)
        plan.append((index, raw, _title_of(row, column, columns)))
        if len(plan) >= cap_count:
            hit_cap = True
            break

    total_planned = len(plan)
    stopped = "count" if hit_cap else None

    if not plan:
        return {
            "ok": False,
            "name": name,
            "column": column,
            "total": 0,
            "duplicate": duplicate,
            "saved": 0,
            "skipped": 0,
            "failed": 0,
            "bytes": 0,
            "reasons": {},
            "reason": "这一列里没有可下载的图片地址",
        }

    os.makedirs(folder, exist_ok=True)
    budget = {"seen": set(), "bytes": 0, "saved": 0, "skipped": 0, "failed": 0}
    reasons: dict[str, int] = {}
    items: list[dict] = []
    lock = threading.Lock()
    last_emit = [0.0]

    def emit(force: bool = False) -> None:
        if on_progress is None:
            return
        now = time.monotonic()
        if not force and now - last_emit[0] < 0.4:
            return
        last_emit[0] = now
        try:
            on_progress(
                {
                    "phase": "images",
                    "total": total_planned,
                    "done": budget["saved"] + budget["skipped"] + budget["failed"],
                    "saved": budget["saved"],
                    "failed": budget["failed"],
                    "bytes": budget["bytes"],
                }
            )
        except Exception:
            pass

    def run_one(index: int, url: str, title: str) -> dict:
        with lock:
            if budget["bytes"] >= cap_bytes:
                return {"status": "skip", "reason": "超出本任务容量上限"}
            seq = index
        base = os.path.join(folder, f"{seq:04d}_{_slug(title) or 'image'}")
        return _fetch_one(url, base, referer, budget, lock)

    emit(force=True)
    try:
        with ThreadPoolExecutor(max_workers=POOL) as pool:
            futures = {
                pool.submit(run_one, index, url, title): (index, url, title)
                for index, url, title in plan
            }
            for future in as_completed(futures):
                index, url, title = futures[future]
                try:
                    result = future.result()
                except Exception as exc:  # 兜底，单张失败不该弄挂任务
                    result = {"status": "fail", "reason": f"{type(exc).__name__}"}

                status = result.get("status")
                with lock:
                    if status == "ok":
                        budget["saved"] += 1
                        budget["bytes"] += result.get("bytes", 0)
                        items.append(
                            {
                                "url": url,
                                "file": result.get("file"),
                                "bytes": result.get("bytes", 0),
                                "title": title[:80],
                            }
                        )
                    elif status in ("dup", "skip"):
                        budget["skipped"] += 1
                        if result.get("reason"):
                            reasons[result["reason"]] = reasons.get(result["reason"], 0) + 1
                    else:
                        budget["failed"] += 1
                        reason = result.get("reason") or "未知原因"
                        reasons[reason] = reasons.get(reason, 0) + 1
                emit()
    except KeyboardInterrupt:
        stopped = stopped or "interrupted"
    emit(force=True)

    if budget["bytes"] >= cap_bytes:
        stopped = "bytes"

    report = {
        "ok": budget["saved"] > 0,
        "name": name,
        "dir": os.path.join("out", "images", name).replace(os.sep, "/"),
        "column": column,
        "title_column": pick_title_column(columns, column),
        "total": total_planned,
        "duplicate": duplicate,
        "saved": budget["saved"],
        "skipped": budget["skipped"],
        "failed": budget["failed"],
        "bytes": budget["bytes"],
        "stopped": stopped,
        "reasons": dict(sorted(reasons.items(), key=lambda kv: -kv[1])[:5]),
    }

    if budget["saved"] or budget["failed"]:
        _write_index(folder, report, items)

    return report


def _write_index(folder: str, report: dict, items: list[dict]) -> None:
    payload = {
        "name": report["name"],
        "created": int(time.time()),
        "column": report["column"],
        "total": report["total"],
        "saved": report["saved"],
        "failed": report["failed"],
        "bytes": report["bytes"],
        "items": items,
    }
    try:
        with open(os.path.join(folder, "index.json"), "w", encoding="utf-8") as fh:
            json.dump(payload, fh, ensure_ascii=False, indent=1)
    except OSError:
        pass


# ---------------------------------------------------------------- 统计与清理


def list_sets() -> list[dict]:
    """每个任务目录多大、几张、什么时候建的。按时间从老到新。"""
    if not os.path.isdir(IMAGES_DIR):
        return []
    found = []
    try:
        entries = list(os.scandir(IMAGES_DIR))
    except OSError:
        return []

    for entry in entries:
        try:
            if not entry.is_dir() or entry.name.startswith("."):
                continue
        except OSError:
            continue
        files = 0
        size = 0
        try:
            for f in os.scandir(entry.path):
                if not f.is_file():
                    continue
                try:
                    size += f.stat().st_size
                except OSError:
                    pass
                # index.json 是清单不是图：算进占用（确实占盘），但不计张数，
                # 否则界面上"120 张"永远比用户看到的多一张。
                if f.name.lower().endswith(IMG_EXTS):
                    files += 1
        except OSError:
            continue
        try:
            mtime = int(entry.stat().st_mtime)
        except OSError:
            mtime = 0
        found.append({"name": entry.name, "files": files, "bytes": size, "mtime": mtime})

    found.sort(key=lambda s: s["mtime"])
    return found


def total_bytes() -> int:
    return sum(s["bytes"] for s in list_sets())


def remove_set(name: str) -> dict:
    """删一个任务目录。

    和退出登录一样，先原子改名再尽力清理——改名瞬间生效，
    程序立刻当它不存在，剩下的删不掉也不影响使用。
    """
    safe = safe_name(name)
    folder = os.path.join(IMAGES_DIR, safe)
    if not os.path.isdir(folder):
        return {"ok": False, "message": "没有这个目录", "freed": 0}

    size = 0
    try:
        for f in os.scandir(folder):
            if f.is_file():
                try:
                    size += f.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass

    trash = f"{folder}.removed-{int(time.time())}"
    try:
        os.rename(folder, trash)
    except OSError as exc:
        return {"ok": False, "message": f"删除失败：{exc}", "freed": 0}

    try:
        shutil.rmtree(trash, ignore_errors=True)
    except BaseException:
        # 某些安全策略会直接 SystemExit，别让清理把进程带走
        pass

    return {"ok": True, "message": f"已删除 {safe}", "freed": size}


def purge(max_bytes: int = GLOBAL_MAX, ratio: float = 0.8) -> dict:
    """超出水位线时，从最老的开始删到 ratio。"""
    sets = list_sets()
    total = sum(s["bytes"] for s in sets)
    if total <= max_bytes or not sets:
        return {"removed": 0, "freed": 0, "total": total}

    target = int(max_bytes * ratio)
    freed = 0
    removed = 0
    for item in sets:
        if total - freed <= target:
            break
        result = remove_set(item["name"])
        if result.get("ok"):
            freed += result.get("freed", 0)
            removed += 1

    return {"removed": removed, "freed": freed, "total": total - freed}


def sweep_partials() -> int:
    """上次异常退出留下的 .part，启动时清掉。

    没有这一步，进程被强杀几次之后 out/images 里就会攒下一堆
    半截文件——它们占空间，却在界面上完全看不见。
    """
    if not os.path.isdir(IMAGES_DIR):
        return 0
    removed = 0
    for root, _, files in os.walk(IMAGES_DIR):
        for name in files:
            if not name.endswith(".part"):
                continue
            try:
                os.remove(os.path.join(root, name))
                removed += 1
            except OSError:
                pass
    return removed


def dir_path(name: str) -> str:
    return os.path.join(IMAGES_DIR, safe_name(name))
