"""设置目录必须完整、唯一，并按用户任务组织。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings, settings_catalog


def main() -> int:
    failures = []
    expected_sections = {"live", "reply", "input", "context", "accounts", "system"}
    sections = settings_catalog.SECTIONS
    if {item["id"] for item in sections} != expected_sections:
        failures.append("六个任务域不完整或顺序被改")
    keys = settings_catalog.visible_keys()
    if len(keys) != len(set(keys)):
        failures.append("同一个设置项出现在多个分组")
    internal = {"desktop.app_path", "account.netease_cookie"}
    missing = sorted({key for key, spec in settings.SCHEMA.items()
                      if spec.get("location") == "dialog" and key not in internal} - set(keys))
    if missing:
        failures.append("设置项没有入口：" + "、".join(missing))
    if "voice.context_profile" not in keys:
        failures.append("上下文拼接档位没有入口")
    for group in settings_catalog.GROUPS:
        if group["section"] not in expected_sections:
            failures.append(f"分组挂到不存在的任务域：{group}")
        if not group.get("title") or not group.get("hint"):
            failures.append(f"分组标题或一句说明为空：{group}")
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print(f"设置目录测试通过：6 个任务域 / {len(settings_catalog.GROUPS)} 个分组 / {len(keys)} 个入口")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
