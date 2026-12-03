"""观众弹幕点歌：中台自己收、自己排，模型只负责回话。

第 11 节第 1 项：插件删掉 `dian_ge` 之后，观众在弹幕里说「点歌 晴天」已经没有
入口能排进队列。这里在事件流上补一条不经模型的直连：

    events.jsonl 新弹幕 → lib/song_intent.decide() → queue.submit

模型那条路一点不动：它照旧决定回不回、怎么回，只是不再碰队列。判断词表仍然只有
`lib/song_intent.py` 一份，这里不写任何关键词。

2026-11-09 定下的几条边界，都是为了别在线上直播时凭空多出歌：

1. 只认 `type=chat` 的观众弹幕；麦克风（`mic`）、进场、礼物、我们自己的话都不算。
2. 只排 30 秒内的事件。中台重启会把积压的弹幕补播给适配器，那些是历史，
   照着排会让一开中台就多出好几首歌。
3. 开关 `danmaku.song_direct` 默认开，面板「弹幕回复」组里能关掉；关掉后行为
   回到 1.1.88（弹幕不排歌，只有控制台/脚本/礼物能点）。
"""
from __future__ import annotations

import json
import time

from lib import settings, song_intent

#: 弹幕点歌只认这么新的事件，超出的当补播/历史，不排
FRESH_SECONDS = 30.0
CHAT_TYPES = ("chat",)


def from_event(event: dict, now: float | None = None) -> dict | None:
    """事件字典 → 入队参数，或 None（不是观众点歌）。不碰队列。"""
    if not isinstance(event, dict):
        return None
    if str(event.get("type") or "") not in CHAT_TYPES:
        return None
    text = str(event.get("text") or "").strip()
    if not text:
        return None
    stamp = time.time() if now is None else float(now)
    try:
        ts = float(event.get("ts") or 0.0)
    except (TypeError, ValueError):
        ts = 0.0
    if ts <= 0.0 or stamp - ts > FRESH_SECONDS:
        return None
    source = str(event.get("source") or "douyin").strip().lower()
    verdict = song_intent.decide(text, source)
    action = str(verdict.get("action") or "")
    user = str(event.get("nickname") or event.get("user") or "").strip()
    common = {
        "action": action,
        "event_id": str(event.get("event_id") or ""),
        "viewer_key": str(event.get("viewer_key") or ""),
        "user": user or "观众",
        "source": source or "douyin",
        "text": text,
        "reason": str(verdict.get("reason") or ""),
    }
    if action == "query":
        return common
    if action not in ("original", "cover"):
        return None
    song = str(verdict.get("song") or "").strip()
    if not song:
        return None
    return common | {"song": song, "mode": str(verdict.get("mode") or "original")}


def feed(line: str, now: float | None = None) -> dict | None:
    """事件流的一行 → 入队参数，或 None。

    开关关掉、行不是 JSON、不是观众点歌都返回 None，调用方只管排 None 以外的。
    """
    if not settings.get("danmaku.song_direct"):
        return None
    try:
        event = json.loads(line)
    except (TypeError, ValueError):
        return None
    return from_event(event, now)
