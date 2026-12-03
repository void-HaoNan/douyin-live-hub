"""优先级算法：谁点歌能插队。

两层来源：
- B站大航海：总督 500、提督 300、舰长 200；
- 抖音星守护/守护团：星守护 200，粉丝团按等级给 20-80。
普通点歌基础分 100，所以任何付费身份都能插到普通点歌前面，但彼此之间按等级排。

数据在 data/privileges.json，采集到开通/续费就写进去，点歌时查一次。
"""
from __future__ import annotations

import os
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "data", "privileges.json")
_lock = threading.Lock()

BASE_PRIORITY = 100

GUARD_BONUS = {1: 500, 2: 300, 3: 200}   # 1 总督 / 2 提督 / 3 舰长
STAR_GUARD_BONUS = 200                   # 抖音星守护
FAN_LEVEL_BONUS = [(40, 80), (30, 60), (20, 40), (10, 20), (1, 10)]


def _load() -> dict:
    from lib import jsonio

    data = jsonio.read_json(FILE)
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    from lib import jsonio

    jsonio.write_json(FILE, data)


def _key(platform: str, user: str) -> str:
    return "%s:%s" % (str(platform or "").lower(), str(user or "").strip())


def set_guard(platform: str, user: str, guard_level: int) -> None:
    """开通大航海/星守护：guard_level 1 总督、2 提督、3 舰长；抖音星守护传 0。"""
    key = _key(platform, user)
    if not user:
        return
    with _lock:
        data = _load()
        item = data.get(key) or {}
        item["user"] = user
        item["platform"] = platform
        item["guard_level"] = int(guard_level or 0)
        item["updated"] = time.time()
        data[key] = item
        _save(data)


def set_star_guard(platform: str, user: str) -> None:
    key = _key(platform, user)
    if not user:
        return
    with _lock:
        data = _load()
        item = data.get(key) or {}
        item["user"] = user
        item["platform"] = platform
        item["star_guard"] = True
        item["updated"] = time.time()
        data[key] = item
        _save(data)


def _fan_bonus(level: int) -> int:
    for threshold, bonus in FAN_LEVEL_BONUS:
        if level >= threshold:
            return bonus
    return 0


def bonus_of(platform: str, user: str) -> tuple[int, str]:
    """返回 (插队加分, 身份标签)。"""
    item = _load().get(_key(platform, user)) or {}
    bonus = 0
    labels = []
    guard = int(item.get("guard_level") or 0)
    if guard in GUARD_BONUS:
        bonus += GUARD_BONUS[guard]
        labels.append({1: "总督", 2: "提督", 3: "舰长"}[guard])
    if item.get("star_guard"):
        bonus += STAR_GUARD_BONUS
        labels.append("星守护")
    fan = int(item.get("fan_level") or 0)
    if fan:
        bonus += _fan_bonus(fan)
        labels.append("粉丝团%d级" % fan)
    return bonus, "·".join(labels)


def priority_of(platform: str, user: str) -> dict:
    bonus, label = bonus_of(platform, user)
    return {"priority": BASE_PRIORITY + bonus, "bonus": bonus, "label": label}
