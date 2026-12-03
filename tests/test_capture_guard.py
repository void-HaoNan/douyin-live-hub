# -*- coding: utf-8 -*-
"""采集守护测试：只验判定逻辑，不碰正在跑的采集进程。

判断只有一份实现（capture_supervisor），watchdog 只是转调；这里同时钉住两边：
什么时候该盯、怎么判死、卡死怎么判、重启往哪条路走。

跑法：
    python -X utf8 tests/test_capture_guard.py
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import capture_supervisor as supervisor
import config
import watchdog

failures = []
_real_load = config.load


def load_with(**patch):
    base = dict(_real_load())
    base.update(patch)
    return base


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + ((" " + str(detail)) if detail else ""))
    if not condition:
        failures.append(name)


def main() -> int:
    # 1. 采集不能混进 SERVICES：那个列表被 /services 直接吐给桌宠控制面板
    check("SERVICES 里没有采集项", all(not item.get("capture") for item in watchdog.SERVICES))
    # 1.1.86 起「翻唱中间层」由 AstrBot 插件托管，从 SERVICES 里拿掉，所以是 8 项
    check("SERVICES 仍是 8 项", len(watchdog.SERVICES) == 8, len(watchdog.SERVICES))
    check("翻唱中间层不归守护管", all("翻唱" not in item.get("name", "") for item in watchdog.SERVICES))

    # 2. 按 live_mode 和房间号决定盯谁（watchdog 与管家必须给出同一结论）
    config.load = lambda: load_with(live_mode="bilibili", bilibili_room=12345)
    check("bilibili 模式只盯 B站", [t["name"] for t in watchdog.capture_targets()] == ["B站采集"])
    check("管家也说只盯 B站", [k for k in supervisor.CAPTURES if supervisor.want(k)] == ["bilibili"])
    config.load = lambda: load_with(live_mode="douyin", douyin_room_id="722967869145")
    check("douyin 模式只盯抖音", [t["name"] for t in watchdog.capture_targets()] == ["抖音采集"])
    config.load = lambda: load_with(live_mode="both", bilibili_room=1, douyin_room_id="1")
    check("both 模式盯两个", len(watchdog.capture_targets()) == 2)
    config.load = lambda: load_with(live_mode="bilibili", bilibili_room=0)
    check("没填房间号不盯", watchdog.capture_targets() == [])

    # 3. 判活 + 心跳：自己造一个「命令行里带 bili_capture.py」的进程当诱饵，
    #    不依赖本机此刻是不是真在直播
    import subprocess

    decoy = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)", "bili_capture.py"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory() as tmp:
        real_data = supervisor.DATA
        supervisor.DATA = tmp
        config.load = lambda: load_with(live_mode="bilibili", bilibili_room=12345)
        try:
            time.sleep(1.2)
            with open(os.path.join(tmp, "bili_capture.pid"), "w", encoding="utf-8") as handle:
                handle.write(str(decoy.pid))
            check("看得见在跑的 B站采集", watchdog.capture_alive("bilibili"))
            check("不存在的采集判死", not watchdog.process_alive("no_such_capture_xyz.py"))
            check("is_up 走采集分支",
                  watchdog.is_up({"name": "B站采集", "capture": "bilibili"}) is True)

            check("没有状态文件不判卡死", watchdog.capture_hung("bilibili") is False)
            beat = os.path.join(tmp, supervisor.CAPTURES["bilibili"]["status"])
            with open(beat, "w", encoding="utf-8") as handle:
                handle.write("{}")
            check("刚写的状态文件不算卡死", watchdog.capture_hung("bilibili") is False)
            old = time.time() - supervisor.STALE_SECONDS - 10
            os.utime(beat, (old, old))
            check("超时没更新判卡死", watchdog.capture_hung("bilibili") is True)
            check("卡死时 is_up 为假", watchdog.is_up(
                {"name": "B站采集", "capture": "bilibili"}) is False)
        finally:
            supervisor.DATA = real_data
    decoy.terminate()
    try:
        decoy.wait(timeout=5)
    except subprocess.TimeoutExpired:
        decoy.kill()
    config.load = _real_load

    # 4. 重启路由：采集走杀进程 + 拉起，不碰端口那条路
    calls = []
    real_kill, real_start = watchdog.kill_capture, watchdog.start_capture
    watchdog.kill_capture = lambda key: (calls.append(("kill", key)), 1)[1]
    watchdog.start_capture = lambda key: calls.append(("start", key))
    try:
        watchdog.restart({"name": "B站采集", "capture": "bilibili"}, force=True)
    finally:
        watchdog.kill_capture, watchdog.start_capture = real_kill, real_start
    check("重启先杀后拉", calls == [("kill", "bilibili"), ("start", "bilibili")], calls)

    if failures:
        print("\n失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("\n采集守护测试通过：模式判定 / 判活 / 心跳 / 重启路由")
    return 0


if __name__ == "__main__":
    sys.exit(main())
