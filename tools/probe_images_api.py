"""端到端冒烟：真起服务、真抓一个列表页、真把图下下来。

和 probe_images.py 的分工：那边只测下载器本身（内存、配额、清理），
这边测的是"接口有没有把开关传下去、结果有没有回到前端能读的字段里"。

跑法：python tools/probe_images_api.py
"""

from __future__ import annotations

import http.server
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PORT = int(os.environ.get("CRAWL_PROBE_PORT", "8017"))
BASE = f"http://127.0.0.1:{PORT}"

PASS = 0
FAIL = 0

PIXEL = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
    b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00\x01"
    b"\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82"
)

LIST_PAGE = """<!doctype html><html><body><div class="feed">
{items}
</div></body></html>"""

ITEM = """<div class="card">
  <a href="/detail/{i}"><img class="cover" src="/img/{i}.png" alt="封面"></a>
  <h3 class="title">第 {i} 条测试内容</h3>
  <span class="time">2026-11-0{i}</span>
  <p class="desc">这是第 {i} 条的摘要。</p>
</div>"""


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  → {detail}" if detail else ""))


class Site(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/" or path == "/list":
            body = LIST_PAGE.format(items="\n".join(ITEM.format(i=i) for i in range(1, 6)))
            self._send(body.encode("utf-8"), "text/html; charset=utf-8")
        elif path.startswith("/img/"):
            self._send(PIXEL, "image/png")
        elif path.startswith("/detail/"):
            self._send(b"<html><body>detail</body></html>", "text/html; charset=utf-8")
        else:
            self.send_response(404)
            self.send_header("Content-Length", "0")
            self.end_headers()

    def _send(self, body: bytes, ctype: str) -> None:
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


def post(path: str, payload: dict) -> dict:
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


def get(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=30) as resp:
        return json.loads(resp.read())


def wait_job(job_id: str, seconds: float = 90) -> dict:
    deadline = time.time() + seconds
    while time.time() < deadline:
        job = get(f"/api/jobs/{job_id}")
        if job["status"] in ("done", "error"):
            return job
        time.sleep(0.6)
    raise TimeoutError(f"任务 {job_id} 超时")


def main() -> int:
    site = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Site)
    site_port = site.server_address[1]
    threading.Thread(target=site.serve_forever, daemon=True).start()
    list_url = f"http://127.0.0.1:{site_port}/list"

    env = os.environ.copy()
    env["CRAWL_PORT"] = str(PORT)
    proc = subprocess.Popen(
        [sys.executable, "api.py"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    created_dir = None
    try:
        print("[启动]")
        ok = False
        for _ in range(60):
            try:
                get("/api/health")
                ok = True
                break
            except Exception:
                time.sleep(0.5)
        check("服务起来了", ok)
        if not ok:
            err = proc.stderr.read(2000).decode("utf-8", "replace") if proc.stderr else ""
            print(err)
            return 1

        print("\n[不勾图片]")
        job_id = post("/api/discover", {"url": list_url, "pages": 1})["job_id"]
        job = wait_job(job_id)
        check("任务完成", job["status"] == "done", str(job.get("error")))
        result = job.get("result") or {}
        check("没带 images 字段", "images" not in result, str(result.keys()))
        check("识别出了条目", (result.get("written") or 0) >= 3, str(result.get("written")))

        print("\n[勾上图片]")
        job_id = post("/api/discover", {"url": list_url, "pages": 1, "images": True})["job_id"]
        job = wait_job(job_id)
        check("任务完成", job["status"] == "done", str(job.get("error")))
        result = job.get("result") or {}
        info = result.get("images")
        check("结果里有 images", isinstance(info, dict), str(type(info)))
        if isinstance(info, dict):
            check("识别到图片列", info.get("column") == "图片", str(info.get("column")))
            check("下到了图", (info.get("saved") or 0) >= 3, str(info))
            check("字节数大于 0", (info.get("bytes") or 0) > 0, str(info.get("bytes")))
            check("目录名与 CSV 同源", info.get("name", "").startswith("127.0.0.1_"), str(info.get("name")))
            created_dir = info.get("name")

            folder = os.path.join(ROOT, "out", "images", created_dir)
            check("目录真的建出来了", os.path.isdir(folder), folder)
            if os.path.isdir(folder):
                files = os.listdir(folder)
                check("有图片文件", any(f.endswith(".png") for f in files), str(files))
                check("有清单", "index.json" in files, str(files))
                check("没有 .part", not any(f.endswith(".part") for f in files), str(files))
                with open(os.path.join(folder, "index.json"), encoding="utf-8") as fh:
                    manifest = json.load(fh)
                check("清单里有条目", len(manifest.get("items", [])) >= 3, str(len(manifest.get("items", []))))

        print("\n[缓存统计]")
        storage = get("/api/storage")
        check("有 images 字段", "images" in storage, str(storage.keys()))
        check("图片大小被计入", storage.get("images", 0) > 0, str(storage.get("images")))
        check("total 包含 out", storage["total"] >= storage["out"], str(storage))

        print("\n[图片目录接口]")
        listing = get("/api/images")
        names = [s["name"] for s in listing.get("sets", [])]
        check("列表里能看到这批", created_dir in names, str(names))
        check("总数与 storage 一致", listing["total"] == storage["images"], f'{listing["total"]} vs {storage["images"]}')

        print("\n[只清临时不动图片]")
        cleaned = post("/api/storage/clean", {"target": "temp"})
        check("清了临时目录", cleaned.get("target") == "temp")
        after = get("/api/images")
        check("图片还在", created_dir in [s["name"] for s in after["sets"]])

        print("\n[删图片]")
        req = urllib.request.Request(
            BASE + "/api/images/" + urllib.parse.quote(created_dir), method="DELETE"
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            removed = json.loads(resp.read())
        check("删除成功", removed.get("ok") is True, str(removed))
        check("释放了字节", (removed.get("freed") or 0) > 0, str(removed))
        check("目录没了", not os.path.isdir(os.path.join(ROOT, "out", "images", created_dir)))
        created_dir = None

        print("\n[清理 all 能连图片一起清]")
        job_id = post("/api/discover", {"url": list_url, "pages": 1, "images": True})["job_id"]
        job = wait_job(job_id)
        name2 = ((job.get("result") or {}).get("images") or {}).get("name")
        check("又下了一批", bool(name2), str(name2))
        removed = post("/api/storage/clean", {"target": "all"})
        check("all 删掉了图片", (removed.get("freed") or 0) > 0, str(removed))
        check("图片列表清空", get("/api/images")["count"] == 0, str(get("/api/images")))

    finally:
        proc.terminate()
        try:
            proc.wait(timeout=8)
        except subprocess.TimeoutExpired:
            proc.kill()
        site.shutdown()
        if created_dir:
            shutil.rmtree(os.path.join(ROOT, "out", "images", created_dir), ignore_errors=True)

    print(f"\n{'=' * 48}\n通过 {PASS} 项，失败 {FAIL} 项\n")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    import urllib.parse  # noqa: F401 - 上面用到时才导入也行，这里提前引

    sys.exit(main())
