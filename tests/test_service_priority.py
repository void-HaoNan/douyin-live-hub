"""服务优先级表测试：播放链路必须在快批，慢服务必须在慢批。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import service_priority


def main() -> int:
    failures = []
    tabs = [("中台8897",), ("嵌入8899",), ("守护",), ("语音9880",), ("网易云3003",),
            ("中间层3333",), ("RVC7897",), ("AstrBot6186",), ("SnowLuma5099",)]
    fast, slow = service_priority.split(tabs)
    fast_names = [tab[0] for tab in fast]
    slow_names = [tab[0] for tab in slow]

    for name in ("中台8897", "网易云3003"):
        if name not in fast_names:
            failures.append(f"{name} 必须在第一批（播放链路）")
    for name in ("语音9880", "RVC7897", "中间层3333", "AstrBot6186", "SnowLuma5099"):
        if name not in slow_names:
            failures.append(f"{name} 属于慢服务，必须在第二批")

    if service_priority.READY_PORTS != (8897, 3003):
        failures.append(f"播放就绪端口应该是 8897/3003，实际 {service_priority.READY_PORTS}")
    if service_priority.tier_of("网易云3003") >= service_priority.tier_of("语音9880"):
        failures.append("网易云必须比语音合成优先")
    if service_priority.ready(lambda port: True) is not True:
        failures.append("端口都通时应判定就绪")
    if service_priority.ready(lambda port: port == 8897) is not False:
        failures.append("缺 3003 时不该判定就绪")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"优先级测试：{len(failures)} 项失败")
        return 1
    print("优先级测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
