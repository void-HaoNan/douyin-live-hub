"""现场汇总的接线测试：真跑一次 `tail_events`，确认它把每一行喂给了 live_context。

跑法：
    python -X utf8 tests/test_hub_context_wire.py

为什么要有这个测试：`live_context.feed()` 自己的单测（test_live_context.py）只证明规则对，
证明不了 hub 里那行接线还在、也没被后来的改动删掉。这里把 `hub.EVENTS_FILE` 指到临时文件，
喂一行弹幕和一行「进人」，看现场汇总里是不是只有弹幕。不连中台、不碰真队列。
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
import live_context


def write_events(path: str) -> dict:
    now = time.time()
    chat = {"type": "chat", "nickname": "观众甲", "user_id": "1",
            "text": "这个关卡怎么过", "ts": now, "source": "douyin"}
    enter = {"type": "enter", "nickname": "路人乙", "ts": now}
    lines = [json.dumps(event, ensure_ascii=False) + "\n" for event in (chat, enter)]
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.writelines(lines)
    return chat


async def tail_once(events_file: str, offset_file: str) -> None:
    hub.EVENTS_FILE = events_file
    hub.EVENTS_OFFSET_FILE = offset_file
    hub.clients.clear()
    with suppress(TimeoutError):
        await asyncio.wait_for(hub.tail_events(None), 1.2)


def main() -> int:
    failures = []
    original_submit = hub.queue.submit
    hub.queue.submit = lambda *args: {"ok": True, "duplicate": False}
    live_context.reset()
    try:
        with tempfile.TemporaryDirectory(prefix="context_wire_") as tmp:
            events_file = os.path.join(tmp, "events.jsonl")
            offset_file = os.path.join(tmp, "events.offset")
            chat = write_events(events_file)
            with open(offset_file, "w", encoding="utf-8", newline="\n") as handle:
                handle.write('{"offset": 0}')
            asyncio.run(tail_once(events_file, offset_file))
    finally:
        hub.queue.submit = original_submit

    items = live_context.recent(10)
    if len(items) != 1:
        failures.append(f"应只收 1 条（弹幕），实际 {len(items)} 条："
                        f"{[(i['kind'], i['text']) for i in items]}")
    elif items[0]["text"] != chat["text"] or items[0]["kind"] != "danmaku":
        failures.append(f"收到的不是那条弹幕：{items[0]!r}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("现场汇总接线测试通过：tail_events 把弹幕喂进 live_context，进人不进现场")
    return 0


if __name__ == "__main__":
    sys.exit(main())
