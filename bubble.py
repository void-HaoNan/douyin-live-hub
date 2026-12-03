"""桌宠气泡的唯一写入口：谁说话都往这里写，优先级和时长按 lib/policy 算。

以前只有空闲气泡会写 `%APPDATA%\\dsh-pet-bubble\\say.txt`，游戏解说光出声不出字，
观众听得到看不见；而且两边各写各的，容易互相顶掉。
"""
from __future__ import annotations

import json
import os
import time

from lib import policy

#: 单条气泡最长显示多久（毫秒）。没有 /bubble/clear 调用方，TTL 即寿命。
MAX_TTL_MS = 12000

BUBBLE = os.path.join(os.environ.get("APPDATA", ""), "dsh-pet-bubble", "say.txt")
_STATE = {"prio": -1, "at": 0.0, "text": "", "ttl": 0, "source": ""}

#: 不属于「一轮回复」的来源：解说和闲话照弹，不受「每轮弹气泡」开关影响。
#:
#: 2026-11-12 修：以前是 `if source == "reply"`，而实际传进来的是**平台名**
#: （AstrBot 插件 danmaku.py 发的是 "douyin" / "bilibili"），条件永远不成立，
#: 于是这个开关开也好关也好行为都不变——用户报的「挪到桌宠设置没生效」就是这个。
#: 改用**排除法**：除了明确不是回复的，其余一律当回复。
NON_REPLY_SOURCES = frozenset({"commentary", "idle", "notice"})


def _bubble_enabled() -> bool:
    """每轮回复是否弹气泡（设置里的开关键），读不到就当开着。"""
    try:
        from lib import settings

        return bool(settings.get("billing.bubble"))
    except Exception:  # noqa: BLE001 - 设置读不到不影响气泡
        return True


def is_reply(source: str) -> bool:
    """这次写入属不属于「一轮回复」——决定要不要看 billing.bubble 开关。"""
    return str(source or "").strip().lower() not in NON_REPLY_SOURCES


def show(text: str, prio: int | None = None, ttl: int | None = None, source: str = "") -> bool:
    """写一条气泡。prio 默认按「观众弹幕」那一档，ttl 默认按字数算。"""
    if is_reply(source) and not _bubble_enabled():
        return False
    text = str(text or "").strip()
    if not text:
        # 2026-11-12 修：插件的 _clear_reply_bubble() 就是发空文本清气泡
        # （{"text": "", "prio": 6, "ttl": 1, "source": "reply"}），
        # 这里以前直接 return False，等于「念完清气泡」从没生效过——
        # 主播气泡挂着 prio 6 直到 TTL 到期，欢迎/弹幕回复整段被挡。
        return clear()
    value = int(prio if prio is not None else policy.BUBBLE_VIEWER)
    # 优先级门禁：上一条更高、且还没过期，就不顶掉它。
    # 2026-11-12 用户定：AI 的回复（麦克风或弹幕触发都算）都是主播在说话，写最高档；
    # 弹幕回复以前写 prio 3，会被主播回复挡死，现在按实际身份传值。
    current = _STATE
    if int(current.get("prio") or -1) > value:
        expires = float(current.get("at") or 0.0) + float(current.get("ttl") or 0) / 1000.0
        if time.time() < expires:
            return False
    ms = int(ttl if ttl is not None else policy.bubble_ttl(text))
    # TTL 上限：没有清空气泡的调用方，TTL 就是气泡的实际寿命，不能给到一分钟
    ms = max(1000, min(ms, MAX_TTL_MS))
    try:
        os.makedirs(os.path.dirname(BUBBLE), exist_ok=True)
        payload = {"text": text, "prio": value, "ttl": ms, "source": str(source or "")}
        tmp = BUBBLE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp, BUBBLE)
    except OSError:
        return False
    _STATE.update({"prio": value, "at": time.time(), "text": text, "ttl": ms,
                   "source": str(source or "")})
    return True


def clear() -> bool:
    """清空气泡：语音播完时用，气泡不靠固定时长消失。"""
    try:
        os.makedirs(os.path.dirname(BUBBLE), exist_ok=True)
        payload = {"text": "", "prio": 0, "ttl": 0, "source": "reply"}
        tmp = BUBBLE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False)
        os.replace(tmp, BUBBLE)
    except OSError:
        return False
    _STATE.update({"prio": 0, "at": 0.0, "text": "", "ttl": 0})
    return True


def speech_ttl(text: str) -> int:
    """按语速估这句话多久念完，气泡跟着语音走。"""
    return policy.speech_ttl(text)


def last() -> dict:
    """最近一条气泡（进程内记账，用来判断能不能被低优先级顶掉）。"""
    return dict(_STATE)


def busy_with(now: float | None = None, min_prio: int = policy.BUBBLE_VIEWER) -> bool:
    """现在还挂着一条不低于 min_prio 的气泡吗（没过它的 ttl）。"""
    now = time.time() if now is None else now
    current = _STATE
    if int(current.get("prio") or -1) < int(min_prio):
        return False
    expires = float(current.get("at") or 0.0) + float(current.get("ttl") or 0) / 1000.0
    return now < expires
