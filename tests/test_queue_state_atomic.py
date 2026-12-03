"""队列状态文件的原子写测试：多线程同时落盘，文件必须始终能解析、内容不缺。

跑法：
    python -X utf8 tests/test_queue_state_atomic.py

背景（2026-11-09 审计）：save_state 以前直接 open("w") 全量写，
播放线程每 5 秒写一次、点歌/跳过时又写一次，撞上就可能写坏队列文件，
重启后整份队列读不回来。这里就是复现这个并发场景。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import threading

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import queue_svc


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "queue_state.json")
        queue_svc.STATE = path
        queue_svc._queue = [{"id": i, "song": f"歌{i}"} for i in range(1, 6)]
        queue_svc._current = {"id": 9, "song": "当前这首"}
        queue_svc._resume = {"song": "当前这首", "elapsed": 12.5}

        errors = []

        def worker() -> None:
            for _ in range(20):
                try:
                    queue_svc.save_state()
                except Exception as error:  # noqa: BLE001 - 出错要收集起来看
                    errors.append(error)

        threads = [threading.Thread(target=worker) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        if errors:
            failures.append(f"落盘抛异常 {len(errors)} 次：{errors[0]!r}")

        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except Exception as error:  # noqa: BLE001 - 读不回来就是写坏了
            failures.append(f"并发写后文件读不回来：{error}")
            data = {}

        songs = [item.get("song") for item in data.get("queue") or []]
        if songs != ["歌1", "歌2", "歌3", "歌4", "歌5"]:
            failures.append(f"队列内容不完整：{songs!r}")
        if (data.get("current") or {}).get("song") != "当前这首":
            failures.append(f"current 丢了：{data.get('current')!r}")
        if float((data.get("resume") or {}).get("elapsed") or 0) != 12.5:
            failures.append(f"resume 丢了：{data.get('resume')!r}")
        if os.path.exists(path + ".tmp"):
            failures.append(f"临时文件没被替换掉，留下了 {path}.tmp")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("队列状态原子写测试通过：8 线程 × 20 次并发落盘，文件完整")
    return 0


if __name__ == "__main__":
    sys.exit(main())
