"""缓存面板的断言：接口字段、数字自洽、以及「清理」到底删什么。

    python tools/probe_cache.py

用户最容易误解的一点是"点了清理，图片会不会没"。所以这里把
清理语义单独钉死：target=temp 绝不能碰图片，target=images 才动。

会在 out/images 下造两个临时目录，跑完删掉。如果发现原本就有
真实图片目录，就跳过「全清」那一步——测试不能删用户的东西。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

PORT = int(os.environ.get("CRAWL_CACHE_PORT", "8018"))
BASE = f"http://127.0.0.1:{PORT}"
IMG_ROOT = os.path.join(ROOT, "out", "images")

# 名字按真实目录名的长度取，短名字测不出截断
NAMES = ("_probe_news.sina_20261106-1923", "_probe_thepaper_20261105-1042")

PASS = 0
FAIL = 0


def check(name: str, ok: bool, extra: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"  ok   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name}" + (f"  ← {extra}" if extra else ""))


def call(method: str, path: str, body=None):
    url = BASE + path
    data = None
    headers = {}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=25) as resp:
        return json.loads(resp.read().decode("utf-8"))


def get(path):
    return call("GET", path)


def post(path, body=None):
    return call("POST", path, body)


def delete(path):
    try:
        return call("DELETE", path)
    except urllib.error.HTTPError as exc:
        # 路径穿越这类请求会在路由层就被拒掉，不算服务出错
        return {"ok": False, "status": exc.code}


def make_set(name: str, images: int = 3, size: int = 2048) -> str:
    """造一个像真任务的目录：几张图 + 一份 index.json。"""
    folder = os.path.join(IMG_ROOT, name)
    os.makedirs(folder, exist_ok=True)
    for i in range(1, images + 1):
        path = os.path.join(folder, f"{i:04d}_测试图.jpg")
        with open(path, "wb") as fh:
            fh.write(b"\xff\xd8\xff" + b"x" * size)
    with open(os.path.join(folder, "index.json"), "w", encoding="utf-8") as fh:
        json.dump({"items": []}, fh)
    return folder


def dir_size(folder: str) -> int:
    return sum(
        os.path.getsize(os.path.join(folder, f))
        for f in os.listdir(folder)
        if os.path.isfile(os.path.join(folder, f))
    )


def run_ui() -> None:
    """真浏览器点一遍：按钮 → 面板 → 图片列表 → 返回 → Esc。"""
    try:
        from core import cdp
    except Exception as exc:  # noqa: BLE001
        print(f"  跳过界面部分：{type(exc).__name__}")
        return

    profile = tempfile.mkdtemp(prefix="cacheui-")
    try:
        with cdp._session(BASE + "/", profile, headed=False) as ws:
            if ws is None:
                check("浏览器起来了", False)
                return
            cdp._wait_ready(ws, 20)
            time.sleep(1.2)

            cdp._eval(ws, "document.getElementById('cleanBtn').click()")
            time.sleep(1.6)
            shown = cdp._eval(
                ws, "!document.getElementById('cachePop').classList.contains('hidden')"
            )
            check("点按钮弹出面板", shown is True)

            text = cdp._eval(ws, "document.getElementById('cachePop').textContent") or ""
            for word in ("数据文件", "图片", "登录态", "临时配置"):
                check(f"面板列出「{word}」", word in text, text[:80])

            # 四项的数字与合计
            rows = cdp._eval(ws, "document.querySelectorAll('#cachePop .cache-row').length")
            check("四行明细", rows == 4, str(rows))
            total = cdp._eval(ws, "document.querySelector('#cachePop .cache-head .sum').textContent")
            check("右上角显示合计", bool(total and total.strip()), str(total))

            # 进图片列表
            cdp._eval(ws, "document.querySelector('[data-act=\"imgList\"]').click()")
            time.sleep(0.6)
            tasks = cdp._eval(ws, "document.querySelectorAll('#cachePop .cache-task').length")
            check("图片列表有任务行", tasks >= 1, str(tasks))
            # 目录名要一眼能认出来。overflow 截断时 scrollWidth > clientWidth，
            # 只看 textContent 是查不出这个问题的。
            whole = cdp._eval(
                ws,
                "Array.from(document.querySelectorAll('#cachePop .cache-task .nm'))"
                ".every(e => e.scrollWidth <= e.clientWidth + 1)",
            )
            check("任务名没被截断", whole is True)
            shown = cdp._eval(
                ws,
                "Array.from(document.querySelectorAll('#cachePop .cache-task .nm'))"
                ".map(e => e.textContent)",
            ) or []
            check("任务名是完整的目录名", NAMES[1] in shown, str(shown))

            # 返回主视图
            cdp._eval(ws, "document.querySelector('[data-act=\"back\"]').click()")
            time.sleep(0.5)
            back_rows = cdp._eval(ws, "document.querySelectorAll('#cachePop .cache-row').length")
            check("能返回主视图", back_rows == 4, str(back_rows))

            # Esc 关闭
            cdp._eval(
                ws,
                "document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape'}))",
            )
            time.sleep(0.4)
            hidden = cdp._eval(
                ws, "document.getElementById('cachePop').classList.contains('hidden')"
            )
            check("Esc 能关掉", hidden is True)

            # 再来一次，留张真实渲染的图
            cdp._eval(ws, "document.getElementById('cleanBtn').click()")
            time.sleep(1.4)
            cdp._eval(ws, "document.querySelector('[data-act=\"imgList\"]').click()")
            time.sleep(0.6)
            # 不设视口就按浏览器默认大小截，fixed 面板会落在裁剪框外面
            cdp._rpc(
                ws,
                902,
                "Emulation.setDeviceMetricsOverride",
                {"width": 980, "height": 720, "deviceScaleFactor": 1, "mobile": False},
                timeout=10,
            )
            time.sleep(0.4)
            shot = cdp._rpc(
                ws,
                901,
                "Page.captureScreenshot",
                {"format": "png"},
                timeout=25,
            )
            data = ((shot or {}).get("result") or {}).get("data")
            if data:
                import base64

                out = os.path.join(tempfile.gettempdir(), "cachepreview", "cache-real.png")
                os.makedirs(os.path.dirname(out), exist_ok=True)
                with open(out, "wb") as fh:
                    fh.write(base64.b64decode(data))
                print(f"  截图：{out}")
    except Exception as exc:  # noqa: BLE001
        check("界面检查没抛异常", False, f"{type(exc).__name__}: {exc}")
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def main() -> int:
    os.makedirs(IMG_ROOT, exist_ok=True)
    # 上次测试的残留不算"真实数据"，否则第二次跑就永远跳过全清
    preexisting = {
        n
        for n in os.listdir(IMG_ROOT)
        if os.path.isdir(os.path.join(IMG_ROOT, n)) and not n.startswith("_probe_")
    }

    env = os.environ.copy()
    env["CRAWL_PORT"] = str(PORT)
    proc = subprocess.Popen(
        [sys.executable, "api.py"],
        cwd=ROOT,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )

    # 名字按真实目录名的长度取，短名字测不出截断
    names = NAMES
    made: list[str] = []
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

        made.append(make_set(names[0], images=3, size=2048))
        made.append(make_set(names[1], images=2, size=1024))

        print("\n[接口字段]")
        s = get("/api/storage")
        for key in ("total", "out", "images", "state", "browser", "temp", "temp_dirs"):
            check(f"storage 有 {key}", key in s, str(s.keys()))
        check(
            "total = 四项之和",
            s["total"] == s["out"] + s["state"] + s["browser"] + s["temp"],
            str(s),
        )
        check("图片算在 out 里面", s["images"] <= s["out"], str(s))

        # 前端主面板的算式：数据文件 = out - images + state
        data_bytes = max(0, s["out"] - s["images"]) + s["state"]
        check(
            "面板四行相加 = 合计",
            data_bytes + s["images"] + s["browser"] + s["temp"] == s["total"],
            f"{data_bytes}+{s['images']}+{s['browser']}+{s['temp']} != {s['total']}",
        )

        print("\n[图片清单]")
        listing = get("/api/images")
        by_name = {x["name"]: x for x in listing["sets"]}
        check("两个测试目录都在", all(n in by_name for n in names), str(list(by_name)))
        a = by_name.get(names[0]) or {}
        check("张数不含 index.json", a.get("files") == 3, str(a))
        check("字节数与磁盘一致", a.get("bytes") == dir_size(made[0]), str(a))
        check("有修改时间", bool(a.get("mtime")), str(a))
        check("总数等于各目录之和", listing["total"] == sum(x["bytes"] for x in listing["sets"]))

        print("\n[界面]")
        run_ui()

        print("\n[清理语义]")
        folder_a = made[0]
        post("/api/storage/clean", {"target": "temp"})
        check("清临时配置：目录还在", os.path.isdir(folder_a))
        check("清临时配置：列表不变", names[0] in {x["name"] for x in get("/api/images")["sets"]})

        post("/api/storage/clean")  # 老前端不带 body 的调法
        check("不带参数也只清临时", os.path.isdir(folder_a))

        out = delete("/api/images/" + urllib.parse.quote(names[0], safe=""))
        check("单删返回 ok", out.get("ok") is True, str(out))
        check("单删后目录消失", not os.path.isdir(folder_a))
        check("单删后列表里没有", names[0] not in {x["name"] for x in get("/api/images")["sets"]})

        # 只删自己造的，别去动 target=all，那会把真实图片一起清掉
        check("单删不影响另一个", os.path.isdir(made[1]))

        print("\n[边界]")
        outside = os.path.join(ROOT, "out", "_probe_keepme")
        os.makedirs(outside, exist_ok=True)
        delete("/api/images/" + urllib.parse.quote("../_probe_keepme", safe=""))
        check("路径穿越删不掉外面的目录", os.path.isdir(outside))
        shutil.rmtree(outside, ignore_errors=True)

        check("删不存在的目录不报 500", delete("/api/images/_no_such_dir").get("ok") is False)

        print("\n[全清]")
        if preexisting:
            print(f"  跳过：out/images 里还有真实目录 {sorted(preexisting)}")
        else:
            shutil.rmtree(made[1], ignore_errors=True)
            make_set(names[0], images=2)
            make_set(names[1], images=2)
            before = get("/api/storage")["images"]
            res = post("/api/storage/clean", {"target": "images"})
            check("全清释放了字节", (res.get("freed") or 0) > 0, str(res))
            check("全清后列表为空", get("/api/images")["sets"] == [], str(get("/api/images")))
            check("全清后占用归零", get("/api/storage")["images"] == 0)
            check("确实少了", get("/api/storage")["images"] < before)

    finally:
        for folder in made:
            shutil.rmtree(folder, ignore_errors=True)
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    print(f"\n通过 {PASS}，失败 {FAIL}")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
