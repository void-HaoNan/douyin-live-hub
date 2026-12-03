"""界面门禁只能匹配真正的控制台窗口，不能误截同机其它应用。"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tests"))

import gate


def main() -> int:
    failures = []
    cases = [
        ("真实控制台", "大肥鱼直播控制台", "pythonw.exe", True),
        ("源码控制台", "大肥鱼直播控制台", "python.exe", True),
        ("标题首尾空白", "  大肥鱼直播控制台  ", "PYTHONW.EXE", True),
        ("聊天窗口包含项目名", "修复整个直播控制台的所有缺陷 - 大肥鱼直播控制台 - Kimi Code", "Kimi.exe", False),
        ("其它 Python 窗口冒充标题", "大肥鱼直播控制台 - 设置", "pythonw.exe", False),
        ("同名标题的非 Python 进程", "大肥鱼直播控制台", "Kimi.exe", False),
    ]
    for name, title, process, expected in cases:
        got = gate.console_window_match(title, process)
        if got is not expected:
            failures.append(f"{name}：期望 {expected}，实际 {got}")
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("控制台窗口匹配测试通过：精确标题 + Python 进程")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
