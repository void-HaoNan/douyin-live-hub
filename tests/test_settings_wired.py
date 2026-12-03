"""设置目录中的键必须注册、唯一，且点歌直连开关有真实消费方。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings, settings_catalog


def main() -> int:
    failures = []
    keys = list(settings_catalog.visible_keys())
    duplicates = sorted({key for key in keys if keys.count(key) > 1})
    if duplicates:
        failures.append(f"设置目录重复登记：{duplicates}")
    missing = [key for key in keys if key not in settings.SCHEMA]
    if missing:
        failures.append(f"设置目录有未注册键：{missing}")
    wrong_place = [key for key in keys if key in settings.SCHEMA
                   and str(settings.SCHEMA[key].get("location") or "") not in ("dialog", "path", "panel", "account")]
    if wrong_place:
        failures.append(f"这些键的归属位置无效：{wrong_place}")

    target = "danmaku.song_direct"
    if target not in keys:
        failures.append(f"{target} 没有设置入口")
    spec = settings.SCHEMA.get(target) or {}
    if spec.get("type") is not bool or not spec.get("label"):
        failures.append(f"{target} 的布尔类型或标题不完整")
    watch = os.path.join(ROOT, "lib", "song_watch.py")
    with open(watch, encoding="utf-8") as handle:
        if f'settings.get("{target}")' not in handle.read():
            failures.append(f"{target} 在 lib/song_watch.py 里没有消费方")

    if failures:
        for item in failures:
            print(" -", item)
        return 1
    print(f"PASS 设置目录：{len(keys)} 个键都在 SCHEMA，{target} 有消费方")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
