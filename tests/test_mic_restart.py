# -*- coding: utf-8 -*-
"""麦克风线程生命周期测试：关掉麦克风后线程必须真的退出，不能每 5 秒重开。

现场的问题：watch() 看到停止标志就返回，外层 _run() 无条件 sleep 5 秒再重开，
于是关掉麦克风之后每 6 秒重新加载一次 SenseVoice + Silero VAD，
runtime.log 里刷了 1332 次「监听线程退出」，最后 bad allocation。

跑法：
    python -X utf8 tests/test_mic_restart.py
"""
from __future__ import annotations

import os
import sys
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import mic_listen  # noqa: E402


def main() -> int:
    failures = []
    calls = []
    concurrent = {"now": 0, "max": 0}
    lock = threading.Lock()

    def fake_watch(is_busy, printer=print, on_barge=None, stop_event=None):
        with lock:
            calls.append(time.monotonic())
            concurrent["now"] += 1
            concurrent["max"] = max(concurrent["max"], concurrent["now"])
        try:
            while stop_event is not None and not stop_event.is_set():
                time.sleep(0.02)
        finally:
            with lock:
                concurrent["now"] -= 1

    mic_listen.watch = fake_watch
    mic_listen.start(lambda: False, printer=lambda _m: None)
    time.sleep(0.2)

    if not calls:
        failures.append("start() 之后监听线程没跑起来")
    if concurrent["max"] > 1:
        failures.append(f"同一时刻有 {concurrent['max']} 条监听线程")

    # 关：线程应当在 1 秒内真的退出，而不是等 5 秒后重开
    mic_listen.stop()
    deadline = time.monotonic() + 1.0
    while time.monotonic() < deadline and calls and concurrent["now"] > 0:
        time.sleep(0.02)
    if concurrent["now"] != 0:
        failures.append("调用 stop() 后 1 秒内监听线程还在跑")

    before = len(calls)
    time.sleep(1.2)  # 比 5 秒短的等待不够暴露重开；这里直接看有没有新线程起来
    mic_listen.stop()  # 再等一轮，确保不会在 6 秒节拍上复活
    time.sleep(5.2)
    if len(calls) != before:
        failures.append(f"stop() 之后又重开了 {len(calls) - before} 次监听线程")

    # 反复开关不能叠线程：开→关→开，最后只能有一条在跑
    mic_listen.start(lambda: False, printer=lambda _m: None)
    time.sleep(0.1)
    mic_listen.start(lambda: False, printer=lambda _m: None)
    time.sleep(0.2)
    if concurrent["now"] > 1:
        failures.append(f"连续 start() 后同时有 {concurrent['now']} 条监听线程")
    mic_listen.stop()
    time.sleep(0.2)
    if concurrent["now"] != 0:
        failures.append("最后一次 stop() 后线程没退出")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("麦克风线程测试通过：关闭即退出、不自动重开、反复开关不叠线程")
    return 0


if __name__ == "__main__":
    sys.exit(main())
