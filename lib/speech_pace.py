"""说话频率倍数：一个设置控制解说和主动聊天的语量。

设置项 chat.frequency：
- quiet  安静：间隔 ×3
- normal 正常：×1
- chatty 爱说：×0.6

2026-11-09 起支持自动调频：设置里「按活跃度自动调频」打开后，
档位由直播间每分钟弹幕量决定（人少爱说、人多安静），面板手动档位失效；
两条路径共用这里的 level()/factor()，避免各算各的。
"""
from __future__ import annotations

import json
import os
import time

FACTORS = {"quiet": 3.0, "normal": 1.0, "chatty": 0.6}
DEFAULT = "quiet"

EVENTS = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      "data", "events.jsonl")


def _settings():
    from lib import settings

    return settings


def activity_rate(window: float = 60.0, now: float | None = None) -> float:
    """最近 window 秒内的观众弹幕速率（条/分钟），只数 ``type=chat``。

    窗口是「以 now 结尾、长度 window」：时间戳在 [now-window, now] 内才算；
    未来时间戳不算，礼物/进场/麦克风等其它事件也不算。
    """
    if window <= 0:
        return 0.0
    now = time.time() if now is None else float(now)
    try:
        size = os.path.getsize(EVENTS)
        with open(EVENTS, "rb") as handle:
            handle.seek(max(0, size - 65536))
            tail = handle.read().decode("utf-8", "ignore")
    except OSError:
        return 0.0
    count = 0
    for line in tail.splitlines()[-1000:]:
        line = line.strip().lstrip("\ufeff")
        if not line.startswith("{"):
            continue
        try:
            row = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(row, dict):
            continue
        if str(row.get("type") or "").strip().lower() != "chat":
            continue
        try:
            ts = float(row.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if 0.0 <= now - ts <= window:
            count += 1
    return count * (60.0 / window)


def auto_level() -> str:
    """人少→爱说，人多→安静；中间正常。阈值和插件回复三档保持同一口径。"""
    rate = activity_rate()
    if rate <= 6:
        return "chatty"
    if rate <= 25:
        return "normal"
    return "quiet"


def auto_enabled() -> bool:
    try:
        return bool(_settings().get("chat.auto_frequency"))
    except Exception:  # noqa: BLE001 - 读不到按手动
        return False


def level() -> str:
    if auto_enabled():
        return auto_level()
    try:
        value = str(_settings().get("chat.frequency") or DEFAULT)
    except Exception:  # noqa: BLE001 - 读不到按安静处理
        value = DEFAULT
    return value if value in FACTORS else DEFAULT


def factor() -> float:
    return FACTORS.get(level(), FACTORS[DEFAULT])


def explain() -> dict:
    """给面板显示用：当前档位、来源（自动/手动）、活跃度。"""
    rate = round(activity_rate(), 1)
    auto = auto_enabled()
    return {"level": level(), "auto": auto, "rate": rate, "factor": factor()}
