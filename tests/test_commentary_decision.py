"""解说决策的回归测试：节奏要「少而准」，不是有变化就说。"""
import itertools
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import screen_vision as sv


def main() -> int:
    failures = []

    # 这两个测试断言的是「正常」频率下的节奏：把说话频率固定成 normal，跑完还原
    from lib import settings as _settings

    _origin = _settings.get("chat.frequency")
    _settings.set("chat.frequency", "normal")
    try:
        return _run(failures)
    finally:
        _settings.set("chat.frequency", _origin)


def _run(failures) -> int:

    # 1) 热门事件识别
    for event, expect in (("获得：防风草 x1", True), ("钓到：鲤鱼", True),
                          ("结算：胜利", True), ("你在地里", False), ("", False)):
        if sv.is_hot_event(event) is not expect:
            failures.append(f"is_hot_event({event!r}) 应为 {expect}")

    # 2) 冷却递增、封顶，安静后回落
    series = [sv.next_cooldown(n, 0) for n in range(6)]
    if series[0] != sv.BASE_COOLDOWN:
        failures.append(f"第一次冷却应为 {sv.BASE_COOLDOWN}，实际 {series[0]}")
    if not all(b >= a for a, b in itertools.pairwise(series)):
        failures.append(f"冷却应单调不减：{series}")
    if max(series) > sv.MAX_COOLDOWN + 1e-6:
        failures.append(f"冷却超过上限：{max(series)}")
    if abs(sv.next_cooldown(5, sv.QUIET_RESET + 1) - sv.BASE_COOLDOWN) > 1e-6:
        failures.append("安静够久后冷却应回到最快")

    # 3) 刚说完就别再开口
    if sv.decide(0.2, "获得：木头", 1.0, 0):
        failures.append("刚说完 1 秒又开口")

    # 4) 热门事件比小变化优先
    if not sv.decide(0.005, "钓到：鲤鱼", 5.0, 5):
        failures.append("热门事件冷却过半就该说")
    if sv.decide(0.005, "", 5.0, 5):
        failures.append("没有事件、画面几乎没变，不该说")

    # 5) 大变化放宽到两倍冷却
    if not sv.decide(sv.BIG_CHANGE, "", 6.0, 2):
        failures.append("大变化 6 秒还没说")

    # 6) 连说三条后无事件要走最长冷却
    if sv.decide(0.02, "", 8.0, 3):
        failures.append("连说三条后 8 秒又说")
    if not sv.decide(0.02, "", sv.MAX_COOLDOWN + 3, 3):
        failures.append("等过最长冷却还不说")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 解说决策：热门事件优先、大变化放宽、连说递增冷却、安静后回落")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
