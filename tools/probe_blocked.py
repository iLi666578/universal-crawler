"""验证反爬识别：起一个假站点，看各种拒绝方式能不能被正确说清楚。"""

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import yaml

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.runner import run  # noqa: E402

HOST, PORT = "127.0.0.1", 8791

CAPTCHA_PAGE = """<html><head><title>安全验证</title></head><body>
<div class="verify">请完成安全验证后才能继续访问</div>
<script>window.__captcha = true;</script></body></html>"""

ADAPTER = {
    "name": "假站点测试",
    "source": {"type": "html", "url": f"http://{HOST}:{PORT}/captcha", "items": "li.news"},
    "fields": {"title": {"sel": "a", "attr": "text"}},
}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, status, body, ctype="text/html; charset=utf-8"):
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/captcha":
            self._send(200, CAPTCHA_PAGE)
        elif path == "/forbidden":
            self._send(403, "<html><body>Forbidden</body></html>")
        elif path == "/ratelimit":
            self._send(429, "<html><body>Too Many Requests</body></html>")
        elif path == "/apierr":
            self._send(200, json.dumps({"status": -1, "msg": "访问过于频繁，请稍后再试"}), "application/json")
        elif path == "/empty":
            self._send(200, json.dumps({"status": 0, "data": {"items": []}}), "application/json")
        elif path == "/nomatch":
            self._send(200, json.dumps({"status": 0, "data": {"items": [{"title": "x"}]}}), "application/json")
        elif path == "/html-but-json":
            self._send(200, "<html><body>not json</body></html>", "application/json")
        else:
            self._send(404, "not found")


def make_adapter(path, url, kind="html", items="li.news", field="title"):
    cfg = {
        "name": "假站点",
        "source": {"type": kind, "url": url, "items": items},
        "fields": {field: {"path": "title"} if kind == "json" else {"sel": "a", "attr": "text"}},
    }
    with open(path, "w", encoding="utf-8") as fh:
        yaml.safe_dump(cfg, fh, allow_unicode=True)


def main():
    server = HTTPServer((HOST, PORT), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    os.makedirs(".probe", exist_ok=True)
    tmp = os.path.join(".probe", "fake.yaml")
    base = f"http://{HOST}:{PORT}"

    cases = [
        ("验证页（200 但内容是风控）", "/captcha", "html", "li.news", "title"),
        ("403 拒绝", "/forbidden", "html", "li.news", "title"),
        ("429 限流", "/ratelimit", "html", "li.news", "title"),
        ("接口返回风控文案", "/apierr", "json", "data.items", "title"),
        ("接口成功但空数据", "/empty", "json", "data.items", "title"),
        ("接口有数据但路径不对", "/nomatch", "json", "data.list", "title"),
        ("声明 json 却返回网页", "/html-but-json", "json", "data.items", "title"),
    ]

    for label, path, kind, items, field in cases:
        make_adapter(tmp, base + path, kind, items, field)
        r = run(tmp, pages=1, quiet=True, collect=False)
        info = r.get("blocked") or {}
        tag = "拦住" if info.get("blocked") else "未拦住"
        print(f"[{tag}] {label}")
        print(f"        kind={info.get('kind')} | {info.get('title')} | {info.get('message')}")
        if info.get("hint"):
            print(f"        建议: {info['hint'][:60]}")
        print()

    server.shutdown()


if __name__ == "__main__":
    if "--serve" in sys.argv:
        # 给接口联调用的常驻模式
        srv = HTTPServer((HOST, PORT), Handler)
        print(f"serving http://{HOST}:{PORT}", flush=True)
        srv.serve_forever()
    else:
        main()
