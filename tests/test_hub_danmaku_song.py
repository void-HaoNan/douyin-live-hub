"""弹幕点歌中台直连的接线测试：真的跑一次 `tail_events` 的循环，只把入队换成假的。

跑法：
    python -X utf8 tests/test_hub_danmaku_song.py

为什么要起真循环：`lib/song_watch` 的单测只证明判断对，证明不了 hub 里那段接线还在、
参数顺序还对。这里把 `hub.EVENTS_FILE` 指到临时文件、`hub.queue.submit` 换成记账的
假函数，喂一行新弹幕和一行 10 分钟前的旧弹幕，看是不是只排新的那条。
不连中台、不碰真队列。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from contextlib import suppress

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import hub

NOW = time.time()


def write_events(path: str) -> tuple[dict, dict]:
    fresh = {"type": "chat", "nickname": "观众甲", "user_id": "1",
             "text": "点歌 晴天", "ts": NOW, "source": "douyin"}
    stale = {"type": "chat", "nickname": "观众乙", "user_id": "2",
             "text": "点歌 稻香", "ts": NOW - 600, "source": "douyin"}
    lines = [json.dumps(event, ensure_ascii=False) + "\n" for event in (fresh, stale)]
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.writelines(lines)
    return fresh, stale


def write_offset(path: str) -> None:
    # 中台正常是从上一次的断点接着读；没有断点文件时它从末尾开始，测试里要显式给 0。
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write('{"offset": 0}')


async def tail_once(events_file: str, offset_file: str, calls: list) -> None:
    hub.EVENTS_FILE = events_file
    hub.EVENTS_OFFSET_FILE = offset_file
    hub.clients.clear()
    hub.song_service.submit_event = lambda event: calls.append(event) or {"ok": True, "duplicate": False}
    with suppress(TimeoutError):
        await asyncio.wait_for(hub.tail_events(None), 1.2)


def main() -> int:
    failures = []
    original_submit = hub.song_service.submit_event
    original_settings = hub.song_watch.settings.get
    hub.song_watch.settings.get = lambda key: True
    try:
        with tempfile.TemporaryDirectory(prefix="danmaku_song_") as tmp:
            events_file = os.path.join(tmp, "events.jsonl")
            offset_file = os.path.join(tmp, "events.offset")
            fresh, _stale = write_events(events_file)
            write_offset(offset_file)
            calls: list = []
            asyncio.run(tail_once(events_file, offset_file, calls))
    finally:
        hub.song_service.submit_event = original_submit
        hub.song_watch.settings.get = original_settings

    if len(calls) != 1:
        failures.append(f"应只排新弹幕 1 首，实际 {len(calls)} 次：{calls}")
    elif calls[0] != fresh:
        failures.append(f"业务服务收到的事件不对：{calls[0]!r}，应为 {fresh!r}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("弹幕点歌接线测试通过：新弹幕排 1 首、10 分钟前的补播不排")
    return 0


if __name__ == "__main__":
    sys.exit(main())
