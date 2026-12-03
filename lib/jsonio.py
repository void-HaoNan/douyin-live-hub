"""JSON 读写的唯一实现：UTF-8、原子替换、坏文件给默认值。

2026-11-07：项目里原来有十几份 `_load/_save/_read_json/_write_json`，编码、默认值、
要不要原子写各写各的。新代码一律用这里；老的按模块慢慢换过来。
"""
from __future__ import annotations

import json
import os


def read_json(path: str, default=None):
    """读 json；文件不存在或内容坏掉都返回 default，不抛异常。"""
    try:
        with open(path, encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (OSError, json.JSONDecodeError):
        return default


def write_json(path: str, data) -> bool:
    """原子写 json：先写临时文件再替换，避免写一半断电留下坏文件。返回是否成功。"""
    tmp = path + ".tmp"
    try:
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
        return True
    except OSError:
        return False
