"""从中台读 AstrBot 插件的识别配置（只取 API 和密钥，不改插件、不重复维护）。

来源：`%USERPROFILE%/data/config/astrbot_plugin_stt_compat_config.json`
（插件 0.2.1 起含 tencent_app_id；文件带 BOM，用 utf-8-sig 读）。
带 mtime 缓存：用户在插件设置页改完，下一次读就生效，不用重启中台。
"""
from __future__ import annotations

import json
import os

_CACHE: dict = {"at": 0.0, "data": {}}


def config_path() -> str:
    return os.path.join(os.path.expanduser("~"), "data", "config",
                        "astrbot_plugin_stt_compat_config.json")


def load() -> dict:
    """返回插件配置（读不到返回空 dict，不抛）。"""
    path = config_path()
    try:
        mtime = os.path.getmtime(path)
    except OSError:
        return {}
    if _CACHE["at"] == mtime and _CACHE["data"]:
        return _CACHE["data"]
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except Exception:  # noqa: BLE001 - 文件坏了就当没配置
        return {}
    if not isinstance(data, dict):
        return {}
    _CACHE.update({"at": mtime, "data": data})
    return data


def get(name: str) -> str:
    return str(load().get(name) or "").strip()


def doubao_key() -> str:
    return get("doubao_api_key")


def tencent_triple() -> tuple[str, str, str]:
    """(app_id, secret_id, secret_key)，缺一个就返回空三元组。"""
    triple = (get("tencent_app_id"), get("tencent_secret_id"), get("tencent_secret_key"))
    return triple if all(triple) else ("", "", "")


