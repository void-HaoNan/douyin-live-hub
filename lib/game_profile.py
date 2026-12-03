"""按具体游戏存识别配置：ROI 区域、解说侧重点、节奏。

不同游戏（甚至同是 FPS 的 Apex 和三角洲）HUD 布局完全不同，所以必须一款
一份配置，不能按「FPS 模式」这种泛类型套。ROI 用相对坐标 0-1，换分辨率
不用重配；具体数值靠校准在真实画面上框出来。
"""
from __future__ import annotations

import json
import os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FILE = os.path.join(HERE, "data", "games.json")

# selected = 当前游戏模式；none 表示不按游戏解说，退回「描述屏幕」
DEFAULT = {
    "selected": "none",
    "profiles": [
        {
            "id": "stardew",
            "name": "星露谷物语",
            "category": "single",
            "source": "bridge",          # 读 StardewMCPBridge 的真实状态，不靠截图估
            "needs_calibration": False,
            "commentary": "农场日常、种地、钓鱼、下矿、村民好感、季节天气和节日",
            "cooldown": 10.0,
            "idle_gap": 45,
            "idle_interval": 22,
            "idle_lines": [
                "今天下雨，正好省了浇水。",
                "这体力掉得有点快啊。",
                "又到礼拜天了，村里应该有人出摊。",
                "矿洞别下太深，那层怪不少。",
                "这茬作物还有几天能收？",
                "背包是不是快满了。",
                "雨天钓鱼运气会好一点。",
                "该去给村民送点东西了。",
                "金币一千五了，攒着换工具？",
                "傍晚记得回屋睡觉，别晕在外面。",
                "门口那棵树长好久了吧。",
                "鸡舍的蛋又该收了。",
                "春天快过完了，得准备夏天的种子。",
                "今天运气不知道怎么样。",
            ],
            "rois": [
                {"id": "energy", "name": "体力条", "rect": [0.755, 0.925, 0.160, 0.012], "kind": "bar"},
                {"id": "clock", "name": "时间", "rect": [0.885, 0.012, 0.100, 0.045], "kind": "digits"},
                {"id": "money", "name": "金钱", "rect": [0.885, 0.056, 0.100, 0.030], "kind": "digits"},
                {"id": "hotbar", "name": "物品栏", "rect": [0.300, 0.925, 0.400, 0.060], "kind": "motion"},
            ],
        },
        {
            "id": "apex",
            "name": "Apex",
            "category": "fps",
            "needs_calibration": True,
            "commentary": "交战、残血、换弹、队友状态、缩圈和转移",
            "cooldown": 4.0,
            "idle_gap": 25,
            "idle_interval": 15,
            "idle_lines": [
                "这把跳哪，别又跳野区。",
                "护甲碎了，先补个甲。",
                "缩圈了，该往圈里走了。",
                "队友又冲前面去了。",
                "弹药不够了，翻翻箱子。",
                "这波架打得有点亏。",
            ],
            "rois": [
                {"id": "hp", "name": "血量", "rect": [0.360, 0.860, 0.100, 0.030], "kind": "bar"},
                {"id": "shield", "name": "护甲", "rect": [0.360, 0.890, 0.100, 0.025], "kind": "bar"},
                {"id": "ammo", "name": "弹药", "rect": [0.860, 0.860, 0.120, 0.050], "kind": "digits"},
                {"id": "killfeed", "name": "击杀提示", "rect": [0.700, 0.020, 0.280, 0.180], "kind": "text"},
                {"id": "squad", "name": "队友状态", "rect": [0.010, 0.800, 0.220, 0.180], "kind": "motion"},
            ],
        },
        {
            "id": "deltaforce",
            "name": "三角洲",
            "category": "fps",
            "needs_calibration": True,
            "commentary": "交火、掩体、撤离、物资和队友位置",
            "cooldown": 4.0,
            "idle_gap": 25,
            "idle_interval": 15,
            "idle_lines": [
                "这局带什么装备进去？",
                "先摸点物资再往撤离点靠。",
                "队友别走散，这图容易被人架。",
                "听到脚步了，别乱跑。",
            ],
            "rois": [
                {"id": "hp", "name": "血量", "rect": [0.420, 0.900, 0.160, 0.020], "kind": "bar"},
                {"id": "ammo", "name": "弹药", "rect": [0.880, 0.880, 0.100, 0.060], "kind": "digits"},
                {"id": "killfeed", "name": "击杀提示", "rect": [0.720, 0.020, 0.260, 0.140], "kind": "text"},
                {"id": "minimap", "name": "小地图", "rect": [0.010, 0.020, 0.200, 0.200], "kind": "motion"},
            ],
        },
    ],
}


def ensure() -> None:
    if not os.path.isfile(FILE):
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        with open(FILE, "w", encoding="utf-8") as handle:
            json.dump(DEFAULT, handle, ensure_ascii=False, indent=2)


def load() -> dict:
    ensure()
    try:
        with open(FILE, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        if not isinstance(data, dict):
            raise ValueError("games.json 不是对象")
        data.setdefault("selected", "none")
        data.setdefault("profiles", [])
        # 旧配置文件可能缺新字段（解说台词、节奏），按 id 把默认值补齐
        defaults = {p.get("id"): p for p in DEFAULT["profiles"]}
        for prof in data.get("profiles") or []:
            base = defaults.get(prof.get("id"))
            if base:
                for key, value in base.items():
                    prof.setdefault(key, value)
        return data
    except Exception:
        return dict(DEFAULT)


def save(data: dict) -> None:
    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    with open(FILE, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)


def selected() -> str:
    return str(load().get("selected") or "none")


def select(pid: str) -> str:
    data = load()
    ids = {str(p.get("id")) for p in data.get("profiles") or []}
    data["selected"] = pid if pid in ids else "none"
    save(data)
    return data["selected"]


def profiles() -> list[dict]:
    return load().get("profiles") or []


def current() -> dict | None:
    pid = selected()
    return next((p for p in profiles() if str(p.get("id")) == pid), None)


def idle_lines() -> list[str]:
    """当前游戏在没人互动时随机冒的固定台词。"""
    return [str(x) for x in (current() or {}).get("idle_lines") or [] if str(x).strip()]


def idle_gap() -> float:
    try:
        return max(5.0, float((current() or {}).get("idle_gap") or 45))
    except (TypeError, ValueError):
        return 45.0


def idle_interval() -> float:
    try:
        return max(3.0, float((current() or {}).get("idle_interval") or 22))
    except (TypeError, ValueError):
        return 22.0


def rois_abs(width: int, height: int) -> list[dict]:
    """把相对 rect 换算成当前画面像素 rect，供截图后裁切用。"""
    profile = current()
    out = []
    for roi in (profile or {}).get("rois") or []:
        try:
            x, y, w, h = [float(v) for v in roi.get("rect") or []]
        except Exception:
            continue
        out.append({
            "id": roi.get("id"),
            "name": roi.get("name"),
            "kind": roi.get("kind"),
            "box": (int(x * width), int(y * height), max(1, int(w * width)), max(1, int(h * height))),
        })
    return out
