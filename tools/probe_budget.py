"""请求预算的断言（不联网）。

批量抓最容易被封的地方不是识别，是节奏：一小时内几百次请求，站点只会看到
"有人在扫我"。这里钉住三件事：

1. 攒够上限就停（抛 BudgetExceeded），而不是无限等或继续打
2. 被限流后能冷却，冷却期间来的请求会被压住
3. 冷却次数有上限，连着被拒就停手

    python tools/probe_budget.py
"""

from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.fetch import Budget, BudgetExceeded, _retry_after

PASSED = 0
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    global PASSED
    if ok:
        PASSED += 1
        print(f"  ok   {name}")
    else:
        FAILED.append(name)
        print(f"  FAIL {name} {detail}")


def main() -> None:
    print("[1] 上限与计数")
    budget = Budget(per_hour=3)
    for _ in range(3):
        budget.acquire()
    snap = budget.snapshot()
    check("三次请求都记上了", snap["requests"] == 3, str(snap))
    check("快照带上限字段", snap["per_hour"] == 3, str(snap))
    try:
        budget.acquire()
    except BudgetExceeded as exc:
        check("超上限时抛 BudgetExceeded", True)
        check("错误里说清用了多少次", "3 次请求" in str(exc), str(exc)[:60])
    else:
        check("超上限时抛 BudgetExceeded", False, "没有抛异常")

    print("[2] 冷却")
    cooled = Budget(per_hour=100)
    cooled.cool_down(1.2, "HTTP 429")
    start = time.monotonic()
    cooled.acquire()
    waited = time.monotonic() - start
    check("冷却期间会被压住", waited >= 1.1, f"只等了 {waited:.2f}s")
    check("冷却次数记上了", cooled.snapshot()["cooldowns"] == 1, str(cooled.snapshot()))

    print("[3] 冷却有上限")
    stubborn = Budget(per_hour=100)
    stubborn.cool_down(0.01, "第一次")
    stubborn.cool_down(0.01, "第二次")
    try:
        stubborn.cool_down(0.01, "第三次")
    except BudgetExceeded as exc:
        check("连着被拒就停手", True)
        check("提示里说明是连续限流", "限流" in str(exc), str(exc)[:50])
    else:
        check("连着被拒就停手", False, "第三次还允许冷却")

    print("[4] Retry-After")
    check("秒数形式能读", _retry_after("12") == 12.0)
    check("日期形式回退默认值", _retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 30.0)
    check("空值回退默认值", _retry_after(None) == 30.0)
    check("负数被抬到 1 秒", _retry_after("-5") == 1.0)

    print("[5] 冷却不会无限长")
    capped = Budget(per_hour=100)
    capped.cool_down(9999, "对方要求很久")
    # 直接看内部截止时间，不去真等——等 120 秒的测试没人愿意跑
    remaining = capped._cooldown_until - time.monotonic()
    check(
        "冷却被截到上限内",
        remaining <= Budget.MAX_COOLDOWN_SECONDS + 0.5,
        f"还剩 {remaining:.0f}s",
    )

    print()
    if FAILED:
        print(f"{PASSED} 项通过，{len(FAILED)} 项失败：")
        for name in FAILED:
            print("  -", name)
        raise SystemExit(1)
    print(f"全部 {PASSED} 项通过")


if __name__ == "__main__":
    main()
