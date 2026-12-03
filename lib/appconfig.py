"""应用化：设置里的账号信息自动落到各模块读的文件，并报告还缺什么。

启动时调用 apply_to_files()：
- account.netease_cookie / netease_playlist_id → data/config.json
- account.vision_key / base / model → data/vision.json

只写用户填过的值，不覆盖已有文件里的其它字段；留空就不动。
"""
from __future__ import annotations

import json
import os

from lib import settings

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(HERE, "data")

REQUIRED = [
    ("account.netease_cookie", "网易云 MUSIC_U：点歌和歌词要用"),
    ("account.vision_key", "识图 API Key：游戏解说看屏幕要用"),
]


def _read_json(path: str) -> dict:
    try:
        with open(path, encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
    os.replace(tmp, path)



def import_from_files() -> dict:
    """把已有 data 文件里的账号信息导入设置（只在设置为空时填，不覆盖用户改过的）。"""
    imported = []

    cfg = _read_json(os.path.join(DATA, "config.json"))
    if cfg.get("netease_cookie") and not str(settings.get("account.netease_cookie") or "").strip():
        settings.set("account.netease_cookie", str(cfg["netease_cookie"]))
        imported.append("account.netease_cookie")

    vision = _read_json(os.path.join(DATA, "vision.json"))
    for key, src in (("account.vision_key", vision.get("key")),
                     ("account.vision_base", vision.get("base")),
                     ("account.vision_model", vision.get("model"))):
        if src and not str(settings.get(key) or "").strip():
            settings.set(key, str(src))
            imported.append(key)

    return {"imported": imported}


def apply_to_files() -> dict:
    """把设置里的账号信息同步给各模块，返回这次写了哪些文件。"""
    written = []

    cookie = str(settings.get("account.netease_cookie") or "").strip()
    if cookie:
        path = os.path.join(DATA, "config.json")
        data = _read_json(path)
        data["netease_cookie"] = cookie
        _write_json(path, data)
        written.append("config.json")

    key = str(settings.get("account.vision_key") or "").strip()
    if key:
        path = os.path.join(DATA, "vision.json")
        data = _read_json(path)
        data.update({
            "provider": str(data.get("provider") or "siliconflow"),
            "base": str(settings.get("account.vision_base") or data.get("base")
                        or "https://api.siliconflow.cn/v1"),
            "model": str(settings.get("account.vision_model") or data.get("model")
                         or "Qwen/Qwen3-VL-8B-Instruct"),
            "key": key,
        })
        _write_json(path, data)
        written.append("vision.json")

    return {"written": written}


def missing() -> list:
    """返回还没填的必需项：[(key, 提示)]。"""
    out = []
    for key, hint in REQUIRED:
        if not str(settings.get(key) or "").strip():
            out.append((key, hint))
    return out


def snapshot() -> dict:
    return {"ok": True, "missing": missing(), "data_dir": DATA}
