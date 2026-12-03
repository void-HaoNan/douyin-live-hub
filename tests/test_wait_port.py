"""等端口的测试：超时返回 False、等得住晚开的端口、会回调报等待时长。

背景歌单曾经「网易云两分钟没起来就永不自动播放」，这里守住 wait_port 的分支。
"""
from __future__ import annotations

import os
import socket
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import service_health


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def main() -> int:
    failures = []

    # 1) 端口始终不开：超时后返回 False，而且真的等了这么久
    closed = free_port()
    started = time.time()
    got = service_health.wait_port(closed, timeout=0.4, interval=0.1)
    elapsed = time.time() - started
    if got:
        failures.append("端口没开时不该返回 True")
    if elapsed < 0.3:
        failures.append(f"应该在超时后才返回，实际只等了 {elapsed:.2f}s")

    # 2) on_wait 会被调用（用来打「还在等」的日志）
    ticks = []
    service_health.wait_port(closed, timeout=0.5, interval=0.1,
                             on_wait=ticks.append, every=0.0)
    if not ticks:
        failures.append("on_wait 应该被调用")

    # 3) 端口晚 0.35 秒才开：wait_port 要一直等到它开
    port = free_port()
    result = {}

    def _wait() -> None:
        result["ok"] = service_health.wait_port(port, timeout=3.0, interval=0.1)

    waiter = threading.Thread(target=_wait, daemon=True)
    waiter.start()
    time.sleep(0.35)
    server = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server.bind(("127.0.0.1", port))
    server.listen(1)
    waiter.join(timeout=4)
    server.close()
    if not result.get("ok"):
        failures.append("端口晚于 120 秒场景：晚开的端口必须能等到并返回 True")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"等端口测试：{len(failures)} 项失败")
        return 1
    print("等端口测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
