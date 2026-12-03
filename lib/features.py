"""功能开关：新能力默认带在开关后面，出问题一键关，不用改文件回滚。

data/features.json 只写覆盖项，未写的按 DEFAULT。
用法：from lib import features; features.on("voice.direct_tools")
"""
from __future__ import annotations

import os

from lib import apppaths

HERE = apppaths.app_dir()
FILE = os.path.join(HERE, "data", "features.json")

# 名字 → 默认状态。新增功能加一行，消费方用 features.on() 判断。
DEFAULT = {
    "voice.direct": True,        # 主播语音直连模型（流式按句合成）
    "voice.direct_tools": True,  # 直连允许调用点歌/查歌/游戏状态
    "voice.direct_web": True,    # 直连允许联网搜索
    "game.kb_gate": True,        # 游戏资料接口受解说开关门控
    "usage.service": True,       # 记账服务（明细+日汇总，/usage/* 接口）
}


def _load() -> dict:
    from lib import jsonio

    data = jsonio.read_json(FILE)
    return data if isinstance(data, dict) else {}


def on(name: str, default: bool | None = None) -> bool:
    value = _load().get(name)
    if value is None:
        return DEFAULT.get(name, bool(default))
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "on", "yes", "开")
    return bool(value)


def all() -> dict:
    merged = dict(DEFAULT)
    merged.update({key: on(key) for key in _load() if key in DEFAULT})
    return merged
