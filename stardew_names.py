"""读游戏本体导出的英文→中文名词表（见 stardew_names_build.py）。

用途：知识库条目是英文标题，喂给模型时把标题换成游戏里的中文名，
模型说出来的作物、NPC、工具名才和游戏里一致，不会自己音译。
"""
from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "data", "stardew_kb", "names_zh.json")

_cache = {"mtime": None, "lookup": {}}

# 常用地点不在术语表里（模组上报的是内部名），这里兜个底；英文全部小写做键
LOCATIONS = {
    "farm": "农场", "farmhouse": "农舍", "town": "鹈鹕镇", "beach": "海滩",
    "mines": "矿井", "the mines": "矿井", "undergroundmine": "矿井",
    "forest": "森林", "woods": "秘密森林", "backwoods": "边远森林",
    "mountain": "山地", "busstop": "公交站", "desert": "卡利科沙漠",
    "railroad": "铁路", "seedshop": "皮埃尔杂货店", "saloon": "星之果实餐吧",
    "blacksmith": "铁匠铺", "adventureguild": "探险家公会", "hospital": "诊所",
    "sciencehouse": "木匠商店", "ranch": "玛妮牧场", "communitycenter": "社区中心",
    "islandnorth": "姜岛北部", "islandsouth": "姜岛南部", "islandwest": "姜岛西部",
    "islandeast": "姜岛东部", "islandfarmhouse": "姜岛农舍",
}


def _load() -> dict:
    try:
        mtime = os.path.getmtime(FILE)
    except OSError:
        return {}
    if mtime != _cache["mtime"]:
        _cache["mtime"] = mtime
        try:
            with open(FILE, "r", encoding="utf-8") as handle:
                data = json.load(handle)
            lookup = data.get("lookup") or {}
            _cache["lookup"] = {str(k).lower(): str(v) for k, v in lookup.items()}
        except Exception:
            _cache["lookup"] = {}
    return _cache["lookup"]


def zh(english: str) -> str:
    """英文名转中文，查不到就原样返回。"""
    text = str(english or "").strip()
    if not text:
        return text
    found = _load().get(text.lower())
    if found:
        return found
    return LOCATIONS.get(text.lower(), text)


def title_zh(english: str) -> str:
    """标题用：中文名（英文原名）方便模型对应，中文名查不到就只给英文。"""
    text = str(english or "").strip()
    name = zh(text)
    if name and name.lower() != text.lower():
        return f"{name}（{text}）"
    return text


