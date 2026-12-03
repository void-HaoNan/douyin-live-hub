from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    failures = []
    try:
        from lib.identity import new_id, track_key, viewer_key
    except ImportError as error:
        print(f"FAIL 身份模块尚不可导入：{type(error).__name__}: {error}")
        return 1

    cases = [
        (viewer_key(" DouYin ", "u1") == "douyin:u1", "平台应归一化"),
        (viewer_key("douyin", "") == "", "缺 UID 不得生成昵称档案键"),
        (viewer_key("douyin", "0") == "", "0 不是稳定 UID"),
        (viewer_key("douyin", "u1") != viewer_key("bilibili", "u1"), "同 UID 跨平台应隔离"),
        (viewer_key("douyin", "u1") != viewer_key("douyin", "u2"), "同昵称不同 UID 应隔离"),
        (track_key("netease", "42") == "netease:42", "歌曲键应为平台+ID"),
        (track_key("qqmusic", "42") != track_key("netease", "42"), "同 ID 跨平台不得混用"),
        (track_key("netease", "") == "", "缺真实 ID 不得生成正式歌曲键"),
    ]
    for ok, message in cases:
        if not ok:
            failures.append(message)

    first, second = new_id("queue"), new_id("queue")
    if first == second or not first.startswith("queue_") or not second.startswith("queue_"):
        failures.append("任务 ID 必须唯一且带用途前缀")
    if new_id("command") == new_id("command"):
        failures.append("指令 ID 不能重复")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("身份测试通过：观众 / 歌曲 / 指令 / 队列任务")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
