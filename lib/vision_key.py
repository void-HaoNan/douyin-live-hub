"""从 AstrBot 的 provider 配置里取智谱 key。

2026-11-07：屏幕识别、主动互动、记忆召回、闲置气泡四个模块各写了一份 `_api_key`，
内容完全一样。现在统一走这里；AstrBot 换 provider 只改这一处。
"""
from __future__ import annotations

import json
import os


def cmd_config_path() -> str:
    return os.path.join(os.path.expanduser("~"), "data", "cmd_config.json")


def zhipu_api_key() -> str:
    """找 id 里带 zhipu 的 provider 的 api_key；没有就返回空串。"""
    try:
        with open(cmd_config_path(), encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return ""
    for provider in data.get("provider") or []:
        key = str(provider.get("api_key") or "")
        if key and "zhipu" in str(provider.get("id") or ""):
            return key
    return ""
