"""图片下载的断言集：内存、配额、去重、清理。

重点是没法靠肉眼验证的那几条：

  · 下载 12MB 的图时进程峰值内存必须远小于 12MB
    ——如果哪天有人把 iter_content 改成 resp.content，这条会立刻红
  · 失败路径不能留 .part
  · 配额到了要真的停
  · 删除要先改名再删，不能中途留下半个目录

跑法：python tools/probe_images.py
"""

from __future__ import annotations

import http.server
import os
import shutil
import sys
import tempfile
import threading
import tracemalloc

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import images as im  # noqa: E402

PASS = 0
FAIL = 0
SEEN_REFERER = []

SMALL = b"\xff\xd8\xff\xe0" + b"\x00" * (1024 * 1024)
BIG = b"\xff\xd8\xff\xe0" + b"\x00" * (12 * 1024 * 1024)


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  → {detail}" if detail else ""))


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):  # 别刷屏
        pass

    def do_GET(self):
        SEEN_REFERER.append(self.headers.get("Referer", ""))
        path = self.path.split("?")[0]

        if path.startswith("/img/"):
            self._send(200, SMALL, "image/jpeg")
        elif path == "/big.jpg":
            self._send(200, BIG, "image/jpeg")
        elif path == "/webp.png":
            self._send(200, SMALL[:2048], "image/webp")
        elif path == "/huge.jpg":
            # 只给长度，不给内容：代码应该在读完头之后就放弃，
            # 而不是先把 900MB 收下来再判断
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(900 * 1024 * 1024))
            self.end_headers()
            try:
                self.wfile.write(b"\x00" * 1024)
            except OSError:
                pass
            self.close_connection = True
        elif path == "/notimage.jpg":
            self._send(200, b"<html>blocked</html>", "text/html")
        elif path == "/forbidden.jpg":
            self._send(403, b"forbidden", "text/plain")
        elif path == "/broken.jpg":
            self._send(404, b"nope", "text/plain")
        elif path == "/empty.jpg":
            self._send(200, b"", "image/jpeg")
        else:
            self._send(404, b"?", "text/plain")

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        try:
            self.wfile.write(body)
        except OSError:
            pass


def serve() -> tuple[http.server.ThreadingHTTPServer, str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="probe-images-")
    original_dir = im.IMAGES_DIR
    im.IMAGES_DIR = os.path.join(tmp, "images")
    server, base = serve()

    try:
        print("\n[列识别]")
        check(
            "列名命中且值是 URL",
            im.pick_column(["标题", "图片", "价格"], [{"图片": f"{base}/img/1.jpg"}]) == "图片",
        )
        check(
            "列名命中但值是文字，不认",
            im.pick_column(
                ["图片说明", "链接"], [{"图片说明": "一张风景照", "链接": f"{base}/a"}]
            )
            is None,
        )
        check(
            "列名没线索，靠 .jpg 后缀认出",
            im.pick_column(["封面", "x"], [{"封面": "https://cdn.com/a.JPG?v=1"}]) == "封面",
        )
        check(
            "cover_url 这种英文列名",
            im.pick_column(["cover_url"], [{"cover_url": "https://cdn.com/c.png"}]) == "cover_url",
        )
        check("全是文字时返回 None", im.pick_column(["标题"], [{"标题": "abc"}]) is None)
        check("空 rows 返回 None", im.pick_column(["图片"], []) is None)
        check("空 columns 返回 None", im.pick_column([], [{"a": "b"}]) is None)

        print("\n[去重键]")
        check(
            "尺寸参数被剥掉",
            im._dedupe_key("https://cdn/a.jpg?w=200&id=5")
            == im._dedupe_key("https://cdn/a.jpg?w=800&id=5"),
        )
        check(
            "业务参数要保留",
            im._dedupe_key("https://cdn/a.jpg?id=5") != im._dedupe_key("https://cdn/a.jpg?id=6"),
        )
        check("没有 query 时原样返回", im._dedupe_key("https://cdn/a.jpg") == "https://cdn/a.jpg")

        print("\n[文件名]")
        check("挡路径穿越", ".." not in im.safe_name("../../etc/passwd"))
        check("挡斜杠", "/" not in im.safe_name("a/b/c"))
        check("空名有兜底", im.safe_name("") == "images")
        check("非法字符被清掉", "<" not in im._slug("a<b>c"))
        check("超长被截断", len(im._slug("长" * 100)) <= 40)

        print("\n[下载]")
        rows = [
            {"标题": "第一张", "图片": f"{base}/img/1.jpg"},
            {"标题": "第二张", "图片": f"{base}/img/2.jpg"},
            {"标题": "重复的", "图片": f"{base}/img/1.jpg?w=800"},
        ]
        report = im.download("t-basic", rows, "图片", columns=["标题", "图片"], page_url=base)
        check("成功数正确", report["saved"] == 2, str(report))
        check("重复 URL 在规划阶段就被剔除", report["duplicate"] == 1, str(report))
        check("只规划了 2 张", report["total"] == 2, str(report["total"]))
        check("字节数累加", report["bytes"] > 2 * 1024 * 1024, str(report["bytes"]))
        check("返回相对路径", report["dir"].startswith("out/images/"), report["dir"])

        folder = os.path.join(im.IMAGES_DIR, "t-basic")
        files = sorted(os.listdir(folder))
        check("文件名带四位序号", any(f.startswith("0001_") for f in files), str(files))
        check("文件名带标题", any("第一张" in f for f in files), str(files))
        check("扩展名按 Content-Type", any(f.endswith(".jpg") for f in files), str(files))
        check("清单已生成", "index.json" in files, str(files))
        check("没有 .part 残留", not any(f.endswith(".part") for f in files), str(files))
        check("Referer 带上了", any(base in r for r in SEEN_REFERER))

        print("\n[拒绝与失败]")
        bad = [
            {"标题": "不是图", "图片": f"{base}/notimage.jpg"},
            {"标题": "403", "图片": f"{base}/forbidden.jpg"},
            {"标题": "404", "图片": f"{base}/broken.jpg"},
            {"标题": "空文件", "图片": f"{base}/empty.jpg"},
            {"标题": "超大", "图片": f"{base}/huge.jpg"},
        ]
        report = im.download("t-fail", bad, "图片", columns=["标题", "图片"], page_url=base)
        check("全部失败", report["failed"] == 5, str(report))
        check("没有保存任何一张", report["saved"] == 0, str(report))
        check("403 记进原因", "HTTP 403" in report["reasons"], str(report["reasons"]))
        check("404 记进原因", "HTTP 404" in report["reasons"], str(report["reasons"]))
        check(
            "非图片类型被挡住",
            any("不是图片" in k for k in report["reasons"]),
            str(report["reasons"]),
        )
        check(
            "超大文件按长度预判",
            any("单张上限" in k for k in report["reasons"]),
            str(report["reasons"]),
        )
        fail_dir = os.path.join(im.IMAGES_DIR, "t-fail")
        left = os.listdir(fail_dir) if os.path.isdir(fail_dir) else []
        check("失败后没留 .part", not any(f.endswith(".part") for f in left), str(left))
        check("失败后没留图片", not any(f.endswith(".jpg") for f in left), str(left))

        print("\n[内存]")
        big_rows = [{"标题": f"大图{i}", "图片": f"{base}/big.jpg?v={i}"} for i in range(4)]
        tracemalloc.start()
        before, _ = tracemalloc.get_traced_memory()
        tracemalloc.reset_peak()
        im.download("t-big", big_rows, "图片", columns=["标题", "图片"], page_url=base)
        peak, _ = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        peak_mb = peak / 1024 / 1024
        # 4 张 12MB 的图。如果实现退回 resp.content，峰值至少 12MB，
        # 常见情况是 48MB。流式写盘的话，峰值是几百 KB 的块缓冲。
        check(
            f"4×12MB 并发下载峰值 {peak_mb:.1f}MB < 6MB",
            peak_mb < 6,
            f"peaked {peak_mb:.1f}MB，说明整张图被读进了内存",
        )
        big_dir = os.path.join(im.IMAGES_DIR, "t-big")
        big_files = [f for f in os.listdir(big_dir) if f.endswith(".jpg")]
        check("大图确实落盘了", len(big_files) == 4, str(big_files))

        print("\n[配额]")
        many = [{"标题": f"图{i}", "图片": f"{base}/img/{i}.jpg"} for i in range(20)]
        report = im.download(
            "t-limit", many, "图片", columns=["标题", "图片"], page_url=base, limit=5
        )
        check("limit 截断到 5", report["total"] == 5, str(report["total"]))
        check("数量到顶标记 stopped=count", report["stopped"] == "count", str(report["stopped"]))

        report = im.download(
            "t-bytes",
            many,
            "图片",
            columns=["标题", "图片"],
            page_url=base,
            max_bytes=3 * 1024 * 1024,
        )
        check("字节配额触发 stopped=bytes", report["stopped"] == "bytes", str(report["stopped"]))
        # 并发 4 会有最多 3 张的超出，不该无限涨
        check(
            "字节配额没被突破太多",
            report["bytes"] < 8 * 1024 * 1024,
            f"{report['bytes'] / 1024 / 1024:.1f}MB",
        )

        print("\n[进度回调]")
        events = []
        im.download(
            "t-progress",
            many[:6],
            "图片",
            columns=["标题", "图片"],
            page_url=base,
            on_progress=events.append,
        )
        check("收到进度事件", len(events) >= 2, str(len(events)))
        check("阶段标记正确", all(e.get("phase") == "images" for e in events))
        check("done 递增到 total", events[-1]["done"] == events[-1]["total"], str(events[-1]))

        print("\n[统计与清理]")
        sets = im.list_sets()
        check("列出了目录", len(sets) >= 4, str([s["name"] for s in sets]))
        names = [s["name"] for s in sets]
        check("按时间从老到新", names[0] == "t-basic", str(names[:3]))
        basic = next(s for s in sets if s["name"] == "t-basic")
        # index.json 是清单不是图：算大小，不计张数
        check("张数不含清单文件", basic["files"] == 2, str(basic))
        check("大小含清单文件", basic["bytes"] > 2 * 1024 * 1024, str(basic))
        check("总数等于各项之和", im.total_bytes() == sum(s["bytes"] for s in sets))

        before_total = im.total_bytes()
        outcome = im.remove_set("t-limit")
        check("删除成功", outcome["ok"] is True)
        check("释放的字节数对得上", outcome["freed"] > 0, str(outcome))
        check("目录真的没了", not os.path.isdir(os.path.join(im.IMAGES_DIR, "t-limit")))
        check("总量减少", im.total_bytes() < before_total)
        check("删不存在的目录不报错", im.remove_set("不存在的").get("ok") is False)

        # 先验 .part 清理：模拟一次异常退出留下的半截文件
        part = os.path.join(im.IMAGES_DIR, "t-big", "0099_x.jpg.part")
        os.makedirs(os.path.dirname(part), exist_ok=True)
        with open(part, "wb") as fh:
            fh.write(b"half")
        removed = im.sweep_partials()
        check("sweep 清掉 .part", removed == 1, str(removed))
        check(".part 文件已消失", not os.path.exists(part))

        # purge：把水位压到很小，应该从最老的开始删
        oldest = im.list_sets()[0]["name"]
        result = im.purge(max_bytes=3 * 1024 * 1024, ratio=0.5)
        check("purge 删掉了东西", result["removed"] >= 1, str(result))
        check("最老的先被删", not os.path.isdir(os.path.join(im.IMAGES_DIR, oldest)))

        print("\n[边界]")
        check(
            "空 rows 返回说明",
            im.download("t-empty", [], "图片", columns=["图片"])["ok"] is False,
        )
        check(
            "列里没 URL 时说明原因",
            "没有可下载" in im.download(
                "t-nourl", [{"图片": "不是链接"}], "图片", columns=["图片"]
            ).get("reason", ""),
        )
        # 目录名带 ../ 也不能跑出 images 根目录
        evil = im.download(
            "../../evil",
            [{"标题": "x", "图片": f"{base}/img/9.jpg"}],
            "图片",
            columns=["标题", "图片"],
            page_url=base,
        )
        check("恶意目录名被压平", "/" not in evil["name"] and ".." not in evil["name"], evil["name"])
        check(
            "仍然落在 images 下",
            os.path.isdir(os.path.join(im.IMAGES_DIR, evil["name"])),
        )

    finally:
        im.IMAGES_DIR = original_dir
        server.shutdown()
        shutil.rmtree(tmp, ignore_errors=True)

    print(f"\n{'=' * 48}\n通过 {PASS} 项，失败 {FAIL} 项\n")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
