"""慢服务端口未开但进程已在加载时，不得再后台直起一份。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import start_services


def main() -> int:
    failures = []
    tab = ("RVC7897", "cwd", ["cmd"], 7897, "webui.py")
    original_port = start_services.port_open
    original_process = start_services.process_running
    try:
        start_services.port_open = lambda _port: False
        start_services.process_running = lambda marker: marker == "webui.py"
        missing = start_services._still_missing([tab])
        if missing:
            failures.append("webui.py 已在加载，仍被列入二次启动清单")

        start_services.process_running = lambda _marker: False
        missing = start_services._still_missing([tab])
        if missing != [tab]:
            failures.append("端口和进程都不存在时，应保留后台启动兜底")
    finally:
        start_services.port_open = original_port
        start_services.process_running = original_process

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("慢服务启动测试通过：加载中不重复 / 真缺失才兜底")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
