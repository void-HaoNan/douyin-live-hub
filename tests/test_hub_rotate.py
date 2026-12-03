"""中台补播循环里的滚动：追平文件末尾才滚，滚完把断点归零。

滚动本身是纯改名（内容都还在 .old），但还没广播出去的行如果被一起切进 .old，
适配器就再也收不到了；所以 hub 只在「读到位置 == 文件末尾」时动手。
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from contextlib import suppress

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hub

LIMIT = 5 * 1024 * 1024


def make_big(path: str) -> int:
    """一个超长但不合法的行：补播循环读到它只会当历史，不会进待播队列。"""
    size = LIMIT + 1024
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("x" * size)
        handle.write("\n")
    return size + 1


async def run_tail(events_file: str, offset_file: str) -> None:
    hub.EVENTS_FILE = events_file
    hub.EVENTS_OFFSET_FILE = offset_file
    hub.ROTATE_EVERY_TICKS = 1
    hub.clients.clear()
    hub.song_watch.feed = lambda line: None  # 这段只验滚动，不验点歌
    with suppress(TimeoutError):
        await asyncio.wait_for(hub.tail_events(None), 1.4)


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory(prefix="hub_rotate_") as tmp:
        events_file = os.path.join(tmp, "events.jsonl")
        chat_file = os.path.join(tmp, "chat_log.jsonl")
        offset_file = os.path.join(tmp, "events_offset.json")
        events_size = make_big(events_file)
        chat_size = make_big(chat_file)
        with open(offset_file, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(json.dumps({"offset": events_size}))

        asyncio.run(run_tail(events_file, offset_file))

        if os.path.isfile(events_file) or os.path.isfile(chat_file):
            failures.append("两个文件到量后都应改名滚走，实际原文件还在")
        if not os.path.isfile(events_file + ".old") or os.path.getsize(events_file + ".old") != events_size:
            failures.append("events.jsonl.old 应保留原内容")
        if not os.path.isfile(chat_file + ".old") or os.path.getsize(chat_file + ".old") != chat_size:
            failures.append("chat_log.jsonl.old 应保留原内容")
        try:
            with open(offset_file, encoding="utf-8") as handle:
                offset = int(json.load(handle).get("offset") or 0)
        except Exception as error:  # noqa: BLE001 - 读不出来就是失败
            offset = -1
            failures.append(f"断点文件读不出来：{error}")
        if offset != 0:
            failures.append(f"events 滚完断点应归零，实际 {offset}")

        # 没到量的文件不该被滚：小文件放回去再跑一小会儿
        small = os.path.join(tmp, "small.jsonl")
        with open(small, "w", encoding="utf-8", newline="\n") as handle:
            handle.write('{"type": "chat", "text": "hi", "ts": 0}\n')
        asyncio.run(run_tail(small, offset_file))
        if not os.path.isfile(small) or os.path.exists(small + ".old"):
            failures.append("没到门槛的文件不该被滚")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("中台滚动测试通过：到量滚走、旧内容留 .old、断点归零、小文件不动")
    return 0


if __name__ == "__main__":
    sys.exit(main())
