"""礼物计价：所有礼物统一换算成「电池」再记账。

2026-11-03 重新定的口径（之前的表格是错的）：

- 平台原始值：B站 推送里的礼物价格是**金瓜子**，不是钻石；
- 换算：100 金瓜子 = 1 电池，10 电池 = 1 元；
- 抖音的抖币按 1:1 当电池（1 抖币 ≈ 0.1 元），两边同一套账；
- 人气票 = 1 电池（免费礼物，但有面值），小心心 = 1 电池，辣条 = 100 电池（10 元）。

对外统一用「电池」，展示时按需要换算成元。好感度按电池加分，配一个单次上限，
避免一个大礼物把分数顶穿。
"""
from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GIFTS_FILE = os.path.join(HERE, "data", "gifts.json")

GOLD_PER_BATTERY = 100      # B站：100 金瓜子 = 1 电池
BATTERY_PER_YUAN = 10       # 10 电池 = 1 元
GIFT_SCORE_PER_BATTERY = 0.1   # 好感度：1 电池 +0.1 分
GIFT_SCORE_CAP = 50.0          # 单次礼物最多加 50 分（按 500 电池封顶）

# 表里没收录、又需要兜底的常见礼物（单位：电池）
KNOWN_BATTERY = {
    "人气票": 1, "小心心": 1, "辣条": 100, "牛哇": 100, "小花花": 1,
    "棒棒糖": 9, "打call": 100, "干杯": 100, "舰长": 1980, "提督": 19980,
    "总督": 199980,
}

_table = None


def _load_table() -> dict:
    """gifts.json 的 price 字段是电池（小心心=1、棒棒糖=9 都对得上）。"""
    global _table
    if _table is not None:
        return _table
    table = {}
    try:
        with open(GIFTS_FILE, "r", encoding="utf-8-sig") as handle:
            rows = json.load(handle)
        for row in rows:
            name = str(row.get("name") or "").strip()
            price = int(row.get("price") or 0)
            if name and price > 0:
                table[name] = price
    except Exception:
        table = {}
    table.update({k: v for k, v in KNOWN_BATTERY.items() if k not in table})
    _table = table
    return table


def battery_of(name: str, gold: int = 0) -> int:
    """算出这个礼物值多少电池：优先查表，查不到按金瓜子折算。"""
    name = str(name or "").strip()
    if name in KNOWN_BATTERY:
        return int(KNOWN_BATTERY[name])
    table = _load_table()
    if name in table:
        return int(table[name])
    if gold:
        return max(1, int(round(gold / GOLD_PER_BATTERY)))
    return 0


def to_yuan(battery: int) -> float:
    return round(int(battery or 0) / BATTERY_PER_YUAN, 2)


def describe(name: str, battery: int, count: int = 1) -> str:
    """日志/气泡用的一句话，不出现「钻石」。"""
    total = int(battery or 0) * max(1, int(count or 1))
    return "%s×%d（%d 电池，约 %.2f 元）" % (name, max(1, int(count or 1)), total, to_yuan(total))
