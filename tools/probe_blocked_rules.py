"""拦截判定的离线断言（不联网、不起服务）。

`probe_blocked.py` 是起假站点看"整条链路怎么报"，这个只管判定规则本身：
漏报（把风控页说成"没找到列表"）和误报（正文提到"验证码"就说被拦）都要钉住。

    python tools/probe_blocked_rules.py
"""

from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.blocked import diagnose, from_url, summarize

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


# 知乎的登录墙：HTML 有 27 KB（一堆脚本），正文只有一张登录表单
LOGIN_PAGE = (
    "<html><head><title>安全验证 - 知乎</title></head><body>"
    "<script>" + "var a=1;" * 500 + "</script>"
    "<div>打开知乎App 在「我的页」右上角打开扫一扫</div>"
    "<div>验证码登录 密码登录 登录/注册</div>"
    "<div>获取短信验证码 忘记密码 其他方式登录</div></body></html>"
)

# 京东风控页：标题"京东验证"，正文几乎没有
CHALLENGE_PAGE = (
    "<html><head><title>京东验证</title></head><body>"
    "<script>window.bp_bizid='JDR_shields'</script></body></html>"
)

# 36氪：火山引擎 WAF
WAF_PAGE = (
    "<html><head><title>安全检测</title></head><body>"
    "<div>正在进行安全检测... 为保障您的访问安全，系统正在检测当前网络环境</div>"
    "</body></html>"
)

ARTICLE = (
    "<html><body><article>"
    + "".join(
        f"<h2>第 {i} 篇：验证码与登录安全的产品设计</h2>"
        "<p>这篇文章讨论验证码、登录、风控策略，以及它们对用户体验的影响。"
        "内容足够长，用来模拟正常正文页，而不是拦截页。</p>"
        for i in range(6)
    )
    + "</article></body></html>"
)


def main() -> None:
    print("[1] 登录墙：HTML 不小，正文只有登录表单")
    info = diagnose(200, LOGIN_PAGE, "html")
    check("认出登录墙", bool(info) and info["kind"] == "login",
          "" if not info else str(info["kind"]))
    check("建议里提到登录", "登录" in summarize(info or {}))

    print("[2] 风控页")
    for label, page in (("京东验证页", CHALLENGE_PAGE), ("火山引擎 WAF", WAF_PAGE)):
        got = diagnose(200, page, "html")
        check(f"认出{label}", bool(got) and got["kind"] == "challenge",
              "" if not got else str(got["kind"]))

    print("[3] 正常文章提到「验证码」不能误报")
    check("正文提验证码不算被拦", diagnose(200, ARTICLE, "html") is None)

    print("[4] 按重定向后的地址判断")
    jumped = from_url("https://cfe.m.jd.com/privatedomain/risk_handler/03101900/?evApi=x")
    check("京东风控跳转", bool(jumped) and jumped["kind"] == "challenge",
          "" if not jumped else str(jumped["kind"]))
    relogin = from_url("https://www.zhihu.com/account/unhuman?type=U4E3Z1&need_login=true")
    check("知乎登录跳转", bool(relogin) and relogin["kind"] == "login",
          "" if not relogin else str(relogin["kind"]))
    check("普通地址不误判", from_url("https://www.gov.cn/zhengce/zuixin/") is None)

    print("[5] 状态码")
    check("401 → 需要登录", (diagnose(401, "", "html") or {}).get("kind") == "login")
    check("403 → 被拒绝", (diagnose(403, "", "html") or {}).get("kind") == "forbidden")
    check("429 → 限流", (diagnose(429, "", "html") or {}).get("kind") == "rate_limit")

    print()
    if FAILED:
        print(f"{PASSED} 项通过，{len(FAILED)} 项失败：")
        for name in FAILED:
            print("  -", name)
        raise SystemExit(1)
    print(f"全部 {PASSED} 项通过")


if __name__ == "__main__":
    main()
