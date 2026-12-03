"""读星露谷 StardewMCPBridge 模组写的 bridge_data.json，把真实游戏状态变成解说事件。

为什么不用截图 OCR：模组每 ~0.5 秒把 time/天气/地点/血量/体力/金钱/NPC 原子写进
JSON，这些是精确值，零延迟、零模型成本；截图只用来补充「画面里长什么样」。
路径来自 amarisaster/StardewValley-MCP 的 smapi-mod，写在自己模组目录下。
"""
from __future__ import annotations

import json
import os
import time

import stardew_names

#: 游戏安装目录：优先读环境变量，其次 Steam 默认位置（这台的 Steam 装在 D 盘，
#: 所以两条都留；换机器只改环境变量 STARDEW_DIR，不用动代码）
STARDEW_DIR = (os.environ.get("STARDEW_DIR")
               or r"D:\Program Files (x86)\Steam\steamapps\common\Stardew Valley")
BRIDGE = os.path.join(STARDEW_DIR, "Mods", "StardewMCPBridge", "bridge_data.json")

_cache = {"mtime": None, "data": None}


#: 桥接数据超过这么多秒没更新就当作「游戏没开」，避免拿昨天存档的状态去解说
STALE_SECONDS = 90.0


def read(path: str = BRIDGE) -> dict | None:
    """读一次桥接状态；文件没变就用缓存，避免每帧读盘。

    2026-11-05 加：模组不写的时候文件会一直留着旧内容（实测停了一天还在），
    光看「文件存在」会把昨天下雨、昨天在农舍当成现在，解说全错。按 mtime 判新旧。
    """
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    if time.time() - mtime > STALE_SECONDS:
        return None   # 游戏没在跑（或模组没写），调用方会退回 ROI/整屏判断
    if mtime == _cache["mtime"]:
        return _cache["data"]
    try:
        with open(path, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            data = None
    except Exception:
        data = None
    _cache["mtime"] = mtime
    _cache["data"] = data
    return data


def _clock(minutes: int) -> str:
    """游戏时间 900 -> 09:00；2400 之后按次日算。"""
    minutes = int(minutes or 0) % 2400
    return "%02d:%02d" % (minutes // 100, minutes % 100)


def _season_zh(season) -> str:
    """spring/summer/fall/winter 翻成中文，查不到原样返回。"""
    return {"spring": "春季", "summer": "夏季", "fall": "秋季", "autumn": "秋季",
            "winter": "冬季"}.get(str(season or "").lower(), str(season or ""))


def _weather_zh(weather) -> str:
    """sunny/rain/storm/snow 翻成中文。"""
    return {"sunny": "晴", "rain": "雨", "rainy": "雨", "storm": "雷雨",
            "snow": "雪", "windy": "大风", "green_rain": "绿雨"}.get(
        str(weather or "").lower(), str(weather or ""))


def _int(value) -> int:
    """取整；None/坏值按 0。"""
    try:
        return round(float(value))
    except (TypeError, ValueError):
        return 0


def summary(state: dict) -> str:
    """给解说提示词用的一行事实摘要。"""
    if not state:
        return ""
    player = state.get("player") or {}
    parts = [
        "时间 %s" % _clock(state.get("time")),
        "第 %s 天" % state.get("day"),
        "季节 %s" % _season_zh(state.get("season")),
        "天气 %s" % _weather_zh(state.get("weather")),
        "地点 %s" % stardew_names.zh(state.get("location") or ""),
        "体力 %d" % _int(player.get("stamina")),
        "血 %d" % _int(player.get("health")),
        "金币 %d" % _int(player.get("money")),
    ]
    return "，".join(p for p in parts if not p.endswith("None"))


def events(prev: dict | None, cur: dict) -> list[str]:
    """对比两帧状态，吐出值得解说的事件（中文短句）。"""
    if not cur:
        return []
    out: list[str] = []
    if not prev:
        return out
    p, c = prev.get("player") or {}, cur.get("player") or {}
    try:
        if int(cur.get("time") or 0) // 100 != int(prev.get("time") or 0) // 100:
            out.append("游戏时间跳到 %s" % _clock(cur.get("time")))
    except Exception:
        pass
    try:
        drop = int(p.get("stamina") or 0) - int(c.get("stamina") or 0)
        if drop >= 15:
            out.append("体力掉了 %d" % drop)
    except Exception:
        pass
    try:
        if int(c.get("health") or 0) < int(p.get("health") or 0):
            out.append("掉血了")
    except Exception:
        pass
    try:
        if int(c.get("money") or 0) != int(p.get("money") or 0):
            out.append("金币变成 %s" % c.get("money"))
    except Exception:
        pass
    if (cur.get("location") or "") != (prev.get("location") or ""):
        out.append("换到 %s" % stardew_names.zh(cur.get("location") or "新地方"))
    if (cur.get("weather") or "") != (prev.get("weather") or ""):
        out.append("天气变成 %s" % (cur.get("weather") or ""))
    if (cur.get("day") or 0) != (prev.get("day") or 0):
        out.append("新的一天，第 %s 天" % cur.get("day"))
    return out


def alive(max_age: float = 5.0) -> bool:
    """桥接还在写吗（模组/游戏是否在跑）。"""
    try:
        return time.time() - os.path.getmtime(BRIDGE) <= max_age
    except OSError:
        return False
