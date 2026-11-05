"""用真浏览器点一遍界面，截图确认提示文案显示正常。

前端这种"看着对但跑起来不对"的地方太多，光检查语法没有意义。
这个脚本会：打开页面 → 点第一个适配器 → 点开始采集 → 等完成 → 截图。
"""

import base64
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from core import cdp  # noqa: E402

URL = "http://127.0.0.1:8000/"
INDEX = int(sys.argv[1]) if len(sys.argv) > 1 else 0
OUT = os.path.join(
    tempfile.gettempdir(), sys.argv[2] if len(sys.argv) > 2 else "ui-adapter.png"
)


def main() -> int:
    profile = tempfile.mkdtemp(prefix="uitest-")
    with cdp._session(URL, profile, headed=False) as ws:
        if ws is None:
            print("浏览器没起来")
            return 1

        cdp._wait_ready(ws, 20)
        time.sleep(1.8)

        print("适配器:", cdp._eval(ws, """(() => {
          const list = document.querySelectorAll('.adapter');
          const el = list[%d];
          if (!el) return 'none';
          el.click();
          return el.textContent.trim().replace(/\\s+/g, ' ').slice(0, 30);
        })()""" % INDEX))
        time.sleep(0.8)

        print("按钮:", cdp._eval(ws, """(() => {
          const b = document.getElementById('runBtn');
          if (!b) return 'missing';
          b.click();
          return b.textContent;
        })()"""))

        label = ""
        for _ in range(45):
            time.sleep(1)
            label = cdp._eval(ws, "document.getElementById('progressLabel').textContent") or ""
            if "完成" in label or "失败" in label:
                break
        print("结束时状态:", label)

        time.sleep(1.5)
        print("结果说明:", cdp._eval(ws, "document.getElementById('resultMeta').textContent"))
        print("提示文案:", cdp._eval(ws, "document.getElementById('noticeBox').textContent"))
        print("提示可见:", cdp._eval(ws, """(() => {
          const n = document.getElementById('noticeBox');
          return n.classList.contains('hidden') ? 'no' : 'yes';
        })()"""))
        print("表格行数:", cdp._eval(ws, "document.querySelectorAll('#tbody tr').length"))
        print("日志全文:")
        print(cdp._eval(ws, """Array.from(document.querySelectorAll('#log div'))
          .map(d => '  ' + d.textContent.trim()).join('\\n')"""))
        print("首行内容:", cdp._eval(ws, """(() => {
          const tr = document.querySelector('#tbody tr');
          return tr ? tr.textContent.replace(/\\s+/g, ' ').trim().slice(0, 60) : '空';
        })()"""))
        print("下载按钮:", cdp._eval(ws, """(() => {
          const a = document.getElementById('downloadBtn');
          return (a.getAttribute('aria-disabled') || '-') + ' | ' + (a.title || '-');
        })()"""))

        shot = cdp._rpc(
            ws,
            901,
            "Page.captureScreenshot",
            {"format": "png", "captureBeyondViewport": True,
             "clip": {"x": 0, "y": 0, "width": 1440, "height": 900, "scale": 1}},
            timeout=25,
        )
        data = ((shot or {}).get("result") or {}).get("data")
        if not data:
            print("截图失败")
            return 1
        with open(OUT, "wb") as fh:
            fh.write(base64.b64decode(data))
        print("截图:", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
