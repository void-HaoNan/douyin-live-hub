"""点歌插队分值的测试：特权表必须真的参与排序（2026-11-08 接线前它只被 /privilege 读）。

规则：
- 背景歌单（source=ambient）不参与，-100 留在队尾；
- 普通观众拿到基础分 100；
- 大航海 / 星守护 / 粉丝团按 privilege.py 的表加；
- 调用方给了更高分（礼物价、主播点歌 900）就保持更高。
"""
from __future__ import annotations

import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import privilege
import queue_svc


def main() -> int:
    failures = []
    tmp = tempfile.mkdtemp(prefix="pymss-priv-")
    old_file = privilege.FILE
    try:
        privilege.FILE = os.path.join(tmp, "privileges.json")
        privilege.set_guard("douyin", "舰长甲", 3)      # 舰长 +200
        privilege.set_guard("douyin", "总督丙", 1)      # 总督 +500
        privilege.set_guard("bilibili", "舰长丁", 3)
        privilege.set_star_guard("douyin", "星守护乙")   # 星守护 +200

        cases = [
            ("普通观众", queue_svc.effective_priority("douyin", "路人", 0), 100),
            ("舰长", queue_svc.effective_priority("douyin", "舰长甲", 0), 300),
            ("总督", queue_svc.effective_priority("douyin", "总督丙", 0), 600),
            ("星守护", queue_svc.effective_priority("douyin", "星守护乙", 0), 300),
            ("B站舰长", queue_svc.effective_priority("bilibili", "舰长丁", 0), 300),
            ("主播点歌 900", queue_svc.effective_priority("douyin", "路人", 900), 900),
            ("礼物价更高", queue_svc.effective_priority("douyin", "舰长甲", 1980), 1980),
            ("背景歌单", queue_svc.effective_priority("ambient", "背景歌单", -100), -100),
            ("空身份", queue_svc.effective_priority("douyin", "", 0), 100),
        ]
        for name, got, want in cases:
            if got != want:
                failures.append(f"{name}：期望 {want}，实际 {got}")
    finally:
        privilege.FILE = old_file
        shutil.rmtree(tmp, ignore_errors=True)

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"点歌插队测试：{len(failures)} 项失败")
        return 1
    print("点歌插队测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
