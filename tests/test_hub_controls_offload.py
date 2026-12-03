"""音量与语音开关不能堵住中台事件循环：/volume、/tts/power(关) 的同步活儿必须走线程。

背景（2026-11-09 实测）：`queue.apply_volume` 一次要全进程扫 ffplay 再走 pycaw 逐个会话设音量，
空载中位 22ms、峰值 30ms，进程多时更久；`psutil.net_connections(kind="tcp")` 中位 5.4ms。
这些原来都在 aiohttp 的 handler 里同步跑，请求一多事件循环就跟着一起等。

这个测试不碰真实音频：把 `apply_volume`、`_kill_port_listener` 换成「睡一会儿」的假函数，
然后看事件循环在睡着这段时间里还能不能跑别的协程；顺带确认返回值仍然回给客户端。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hub_handlers_controls as handlers

SLOW_SECONDS = 0.5


class FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self, loads=json.loads):
        return self._payload


def fake_apply_volume(value):
    time.sleep(SLOW_SECONDS)
    return 0.42 if value is None else float(value)


def fake_kill_port_listener(port):
    time.sleep(SLOW_SECONDS)


async def loop_stayed_free(handler, failures: list, label: str) -> object:
    started = time.perf_counter()
    task = asyncio.create_task(handler)
    await asyncio.sleep(0.05)
    woke = time.perf_counter() - started
    if woke > SLOW_SECONDS / 2:
        failures.append(f"{label}：事件循环被堵住 {woke * 1000:.0f}ms 才回来")
    response = await task
    total = time.perf_counter() - started
    if total < SLOW_SECONDS * 0.9:
        failures.append(f"{label}：没等线程返回就回了（{total * 1000:.0f}ms）")
    return response


def read_json(path: str) -> dict:
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


async def body_of(response) -> dict:
    raw = response.text          # aiohttp 3.9+ 是属性，老版本是协程
    if callable(raw):
        raw = await raw()
    return json.loads(raw)


async def main_async(failures: list) -> None:
    with mock.patch.object(handlers.queue, "apply_volume", fake_apply_volume):
        response = await loop_stayed_free(
            handlers.handle_volume(FakeRequest({"value": 0.3})), failures, "/volume")
        body = await body_of(response)
        if abs(float(body.get("applied", 0)) - 0.3) > 0.01:
            failures.append(f"/volume：回包 applied 不对 {body}")
        if abs(float(body.get("volume", 0)) - handlers.queue._base()) > 0.01:
            failures.append(f"/volume：回包 volume 不是基础音量 {body}")

    with tempfile.TemporaryDirectory(prefix="hub_tts_power_") as tmp:
        os.makedirs(os.path.join(tmp, "data"), exist_ok=True)
        with mock.patch.object(handlers, "HERE", tmp), \
                mock.patch.object(handlers, "_kill_port_listener", fake_kill_port_listener), \
                mock.patch.object(handlers, "port_alive", lambda port: False):
            response = await loop_stayed_free(
                handlers.handle_tts_power(FakeRequest({"on": False})), failures, "/tts/power 关")
            body = await body_of(response)
            if body.get("on") is not False:
                failures.append(f"/tts/power 关：回包不对 {body}")
            power_file = os.path.join(tmp, "data", "tts_power.json")
            if not os.path.exists(power_file):
                failures.append("/tts/power 关：没写 tts_power.json")
            else:
                saved = read_json(power_file)
                if saved.get("on") is not False:
                    failures.append(f"/tts/power 关：落盘不对 {saved}")


def main() -> int:
    failures: list = []
    asyncio.run(main_async(failures))
    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"控制接口线程化测试：{len(failures)} 项失败")
        return 1
    print(json.dumps({"ok": True, "slow": SLOW_SECONDS}, ensure_ascii=False))
    print("控制接口线程化测试：全部通过（音量与语音开关期间事件循环没被堵住）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
