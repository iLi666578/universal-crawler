"""会话健康与"登录后自动继续"的断言（不联网、不开窗口）。

这块的价值全在"用户只操作一次"：登录一次 → 关闭窗口 → 任务自己接着跑。
所以这里钉住三件事：
1. 被要求登录时记下 need_login，成功一次就清掉；
2. 登录窗口没开过 / 已关闭时，状态判定不会说错；
3. 会话目录按域名隔离，删掉之后不再算"登录过"。

    python tools/probe_session.py
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core import session

PASSED = 0
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name}" + (f"  ({detail})" if detail else ""))


def main() -> None:
    tmp = tempfile.mkdtemp(prefix="probe-session-")
    session.HEALTH_FILE = os.path.join(tmp, "sessions.json")
    session.PROFILE_ROOT = os.path.join(tmp, "browser")

    print("[1] 健康记录：被要求登录 → 成功一次就清掉")
    url = "https://www.zhihu.com/hot"
    session.record_health(url, need_login=True)
    state = session.health()
    check("记下 need_login", bool(state.get("www.zhihu.com", {}).get("need_login_at")),
          str(state))
    session.record_health(url, ok=True)
    state = session.health()
    entry = state.get("www.zhihu.com", {})
    check("成功后清掉 need_login", not entry.get("need_login_at"), str(entry))
    check("留下 last_ok_at", bool(entry.get("last_ok_at")))

    print("[2] 登录窗口状态")
    idle = session.login_window("https://never-opened.example.com/x")
    check("没开过窗口时 running=False", idle["running"] is False, str(idle))
    check("没开过窗口时没有 pid", idle.get("pid") is None, str(idle))
    check("仍会报告是否有 Cookie", "has_cookie" in idle)

    print("[3] 会话目录按域名隔离")
    a = session.profile_dir("www.a.com")
    b = session.profile_dir("www.b.com")
    check("两个站点目录不同", os.path.abspath(a) != os.path.abspath(b))
    check("目录已创建", os.path.isdir(a) and os.path.isdir(b))
    check("新建目录还没有登录态", session.has_login("www.a.com") is False)

    print("[4] 登录目录原样传给渲染（别被二次 sanitize）")
    from core.universal import _profile_path

    full = session.profile_dir("www.d.com")
    check("完整路径原样返回", os.path.abspath(_profile_path(full, False)) == os.path.abspath(full),
          _profile_path(full, False))
    check("只给站点名时才走 profile_dir",
          os.path.abspath(_profile_path("www.e.com", False))
          == os.path.abspath(session.profile_dir("www.e.com")))

    print("[5] 会话列表带上 need_login 标记")
    session.record_health("https://www.c.com/x", need_login=True)
    session.profile_dir("www.c.com")
    rows = {item["host"]: item for item in session.sessions()}
    check("列表里有 c.com", "www.c.com" in rows, str(list(rows)))
    check("c.com 被标为需要重登", bool(rows.get("www.c.com", {}).get("need_login")))

    print()
    if FAILED:
        print(f"{PASSED} 项通过，{len(FAILED)} 项失败：")
        for name in FAILED:
            print("  -", name)
        raise SystemExit(1)
    print(f"全部 {PASSED} 项通过")


if __name__ == "__main__":
    main()
