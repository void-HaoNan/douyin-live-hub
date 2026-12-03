"""观众活跃度：最近一分钟有多少条弹幕，决定解说该说多还是少。

2026-11-05 用户要求：观众安静时解说多说点，观众活跃时优先互动、解说降频。
这里只负责「量」出活跃度，怎么用它由调用方决定（screen_vision 调速、viewer_engage 保互动）。
"""
from __future__ import annotations

import os
import time

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(HERE, "data", "events.jsonl")

#: 观察窗口（秒）
WINDOW = 60.0
#: 判定门槛：窗口内条数
QUIET_MAX = 0
BUSY_MIN = 3

#: 解说节奏倍数：安静时说得更勤，热闹时让位给互动
PACE = {"quiet": 0.6, "normal": 1.0, "busy": 1.8}


def _tail(path: str, limit: int = 400) -> list:
    from lib import textutil

    return textutil.tail_json(path, limit)


def chat_count(window: float = WINDOW, now: float | None = None, path: str | None = None) -> int:
    """窗口内观众弹幕条数（只数 type=chat，麦克风/系统事件不算）。"""
    now = time.time() if now is None else now
    total = 0
    for item in _tail(path or EVENTS):
        if str(item.get("type") or "") != "chat":
            continue
        try:
            ts = float(item.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if 0 < now - ts <= window:
            total += 1
    return total


def level(window: float = WINDOW, now: float | None = None, path: str | None = None) -> str:
    """quiet（没人说话）/ normal / busy（观众活跃）。"""
    count = chat_count(window, now, path)
    if count <= QUIET_MAX:
        return "quiet"
    if count >= BUSY_MIN:
        return "busy"
    return "normal"


def pace(window: float = WINDOW, now: float | None = None, path: str | None = None) -> float:
    """解说冷却的倍数：安静 0.6（说得勤）、正常 1.0、热闹 1.8（让位给互动）。"""
    return PACE[level(window, now, path)]


def snapshot(window: float = WINDOW) -> dict:
    """给接口/日志看的一行账。"""
    count = chat_count(window)
    now_level = level(window)
    return {"level": now_level, "chat_last_minute": count,
            "pace": PACE[now_level], "window": window}
