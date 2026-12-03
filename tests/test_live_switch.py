"""直播源切换的比对逻辑：没变时不能停/起采集（那是设置保存慢 5 秒的根子）。

跑法：
    python -X utf8 tests/test_live_switch.py
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hub_handlers_live import _source_unchanged

CFG = {"live_mode": "douyin", "douyin_room_id": "722967869145", "bilibili_room": 1943247009}


def main() -> int:
    cases = [
        # cfg, mode, 抖音房间号, B站房间号, 期望「没变」
        (CFG, "douyin", "722967869145", "1943247009", True),    # 一模一样 → 跳过切换
        (CFG, "bilibili", "722967869145", "1943247009", False),  # 只改模式
        (CFG, "douyin", "111", "1943247009", False),             # 只改抖音房间号
        (CFG, "douyin", "722967869145", "111", False),           # 只改 B站房间号
        (CFG, "douyin", "", "1943247009", True),                 # 没传房间号 = 不改，不算变
        (CFG, "douyin", "722967869145", "", True),
        ({"live_mode": "both", "douyin_room_id": "1", "bilibili_room": 2},
         "douyin", "", "", False),                               # 双平台切单平台
    ]
    failures = []
    for cfg, mode, douyin_room, bili_room, expect in cases:
        got = _source_unchanged(cfg, mode, douyin_room, bili_room)
        if got != expect:
            failures.append(f"{mode}/{douyin_room!r}/{bili_room!r} 期望 {expect}，实际 {got}")
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print(f"PASS 直播源比对：{len(cases)} 组用例（没变跳过 / 任一变化都重新切）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
