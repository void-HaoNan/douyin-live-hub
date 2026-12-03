"""联网搜索不能堵住中台事件循环：/tools/web、/tools/song 必须在线程里跑。

背景（2026-11-09 15:13:37、15:19:40 两次 py-spy 抓栈）：中台主线程停在
`handle_tool_web → lib/tools.web_search → urlopen`，一次联网搜索把 `/health`
卡了 5.6 秒，watchdog 判「直播中台掉线」。根因是 handler 在事件循环里做同步 HTTP。

这个测试不联网：把 web_search 换成一个「睡 0.8 秒」的假函数，然后看事件循环
在这 0.8 秒里还能不能跑别的协程。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hub_handlers_usage as handlers

SLOW_SECONDS = 0.8


class FakeRequest:
    def __init__(self, query: str = "测试", limit: str = "3"):
        self.query = {"q": query, "limit": limit}


def fake_web(query, limit):
    time.sleep(SLOW_SECONDS)
    return {"ok": True, "items": [{"title": "假结果"}], "text": "搜到：假结果"}


def fake_song(query, limit):
    time.sleep(SLOW_SECONDS)
    return {"ok": True, "items": [], "text": "搜到：假歌"}


async def check(handler, patched_name: str, fake, expected: str, failures: list) -> None:
    with mock.patch.object(handlers.tools, patched_name, fake):
        started = time.perf_counter()
        task = asyncio.create_task(handler(FakeRequest()))
        # 事件循环若被同步调用堵住，这里要等 0.8 秒才能回来
        await asyncio.sleep(0.05)
        woke = time.perf_counter() - started
        if woke > SLOW_SECONDS / 2:
            failures.append(f"{patched_name}：事件循环被堵住 {woke * 1000:.0f}ms 才回来")
        response = await task
        total = time.perf_counter() - started
    raw = response.text          # aiohttp 3.9+ 是属性，老版本是协程
    if callable(raw):
        raw = await raw()
    body = json.loads(raw)
    if expected not in str(body.get("text") or ""):
        failures.append(f"{patched_name}：返回值不对 {body}")
    if total < SLOW_SECONDS * 0.9:
        failures.append(f"{patched_name}：没等线程返回就回了（{total * 1000:.0f}ms）")


async def main_async(failures: list) -> None:
    await check(handlers.handle_tool_web, "web_search", fake_web, "假结果", failures)
    await check(handlers.handle_tool_song, "song_search", fake_song, "假歌", failures)


def main() -> int:
    failures: list = []
    asyncio.run(main_async(failures))
    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"工具线程化测试：{len(failures)} 项失败")
        return 1
    print(json.dumps({"ok": True, "slow": SLOW_SECONDS}, ensure_ascii=False))
    print("工具线程化测试：全部通过（搜索期间事件循环没被堵住）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
