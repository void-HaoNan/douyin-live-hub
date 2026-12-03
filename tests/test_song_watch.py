"""观众弹幕点歌直连单测：事件流一行进来，该排的排、不该排的不排。

跑法：
    python -X utf8 tests/test_song_watch.py

不连中台、不碰队列、不读真事件文件——只喂字典和 JSON 字符串，判断全在
`lib/song_watch.py` 和 `lib/song_intent.py` 里。
"""
from __future__ import annotations

import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib import song_watch

NOW = 1_800_000_000.0


def event(text: str, *, source: str = "douyin", kind: str = "chat",
          age: float = 0.0, nickname: str = "观众甲") -> dict:
    payload = {"type": kind, "text": text, "nickname": nickname,
               "ts": NOW - age}
    if source:
        payload["source"] = source
    return payload


# (事件, 期望歌名, 期望 mode)；期望歌名 None 表示不该排
CASES = [
    (event("点歌 晴天"), "晴天", "original"),
    (event("唱永世歌"), "永世歌", "cover"),
    (event("大肥鱼，我要点歌无人之境[看]"), "无人之境", "original"),
    # 聊天不是点歌
    (event("今天天气真好"), None, ""),
    # 只有点歌词、没说歌名：意图层给 ask，这里不排（不猜歌名）
    (event("点歌"), None, ""),
    # 只说「点歌」两个字不排，别把观众的问话当命令
    (event("随便聊聊"), None, ""),
    # 30 秒内算新弹幕，超过就是补播/历史
    (event("点歌 晴天", age=29.0), "晴天", "original"),
    (event("点歌 晴天", age=31.0), None, ""),
    # 麦克风、进场、礼物都不走这条
    (event("点歌 晴天", kind="mic"), None, ""),
    (event("点歌 晴天", kind="enter"), None, ""),
    # 礼物来源由礼物那条链路排，这里没有歌名就不重复排
    (event("点歌 晴天", source="gift"), None, ""),
    # 没有 source 的老事件按抖音弹幕处理（早期采集漏了 source）
    (event("点歌 晴天", source=""), "晴天", "original"),
    # 空文本
    (event(""), None, ""),
]


def main() -> int:
    failures = []

    for payload, want_song, want_mode in CASES:
        line = json.dumps(payload, ensure_ascii=False)
        got = song_watch.feed(line, now=NOW)
        label = f"{payload.get('kind')}|{payload.get('source') or '-'}|{payload.get('text') or '-'}"
        if want_song is None:
            if got is not None:
                failures.append(f"{label}：不该排，实际 {got}")
            continue
        if got is None:
            failures.append(f"{label}：应排《{want_song}》，实际没排")
            continue
        if got["song"] != want_song:
            failures.append(f"{label}：歌名应为 {want_song!r}，实际 {got['song']!r}")
        if got["mode"] != want_mode:
            failures.append(f"{label}：mode 应为 {want_mode!r}，实际 {got['mode']!r}")
        if got["user"] != "观众甲":
            failures.append(f"{label}：点歌人应为 观众甲，实际 {got['user']!r}")

    # 没昵称时给个占位，别让队列里出现空名字
    anonymous = song_watch.feed(json.dumps({"type": "chat", "text": "点歌 晴天",
                                            "ts": NOW}, ensure_ascii=False), now=NOW)
    if not anonymous or anonymous["user"] != "观众":
        failures.append(f"没昵称时应记成「观众」，实际 {anonymous}")

    # 坏行不能把中台带崩
    for junk in ("", "not json", "[]", '{"type": "chat"}'):
        if song_watch.feed(junk, now=NOW) is not None:
            failures.append(f"坏行 {junk!r} 不该排歌")

    # 开关关掉：行为回到 1.1.88，弹幕一律不排
    original = song_watch.settings.get
    song_watch.settings.get = lambda key: False
    try:
        off = song_watch.feed(json.dumps(event("点歌 晴天"), ensure_ascii=False), now=NOW)
    finally:
        song_watch.settings.get = original
    if off is not None:
        failures.append(f"danmaku.song_direct 关掉后不该排，实际 {off}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print(f"弹幕点歌直连测试通过：{len(CASES)} 个事件用例 + 3 个边界用例")
    return 0


if __name__ == "__main__":
    sys.exit(main())
