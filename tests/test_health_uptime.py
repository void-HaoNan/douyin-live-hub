"""回归：/health 的 uptime 必须是「中台跑了多少秒」，不能是当前 epoch 秒。

背景（2026-11-08 核查发现）：hub_state.STARTED 原来写死 0.0，
handle_health 用 time.time() - STARTED 算，实际返回 17 亿秒；
`docs/验收表-2026-11-06.md` 还把「uptime 6 秒涨 6」当成通过记了下来——
因为它确实在涨，只是起点错了。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hub_state


def main() -> int:
    failures = []
    now = time.time()
    started = float(hub_state.STARTED)

    if started <= 0:
        failures.append(f"STARTED 仍是 {started!r}，uptime 会算成 epoch 秒")
    elif started > now:
        failures.append(f"STARTED 在未来（{now - started:.0f}s 之前），时钟或赋值有问题")
    else:
        elapsed = now - started
        # 这个测试文件刚起进程就 import，正常应该 < 60 秒
        if elapsed > 600:
            failures.append(f"STARTED 不像刚启动：已经过去 {elapsed:.0f}s")

    # 旧 bug 的特征值：约 1.7e9 秒（=50 多年）
    elapsed_old = now - 0.0
    if elapsed_old < 1e9:
        failures.append("时间戳环境异常：epoch 秒应大于 1e9，测试前提不成立")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"uptime 测试：{len(failures)} 项失败")
        return 1
    print("uptime 测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
