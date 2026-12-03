"""游戏模式的判断测试：只有「解说开 + 选了游戏 + 游戏在跑」才算，翻唱才让路。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import game_mode


def set_state(commentary: bool, profile: bool, running: bool) -> None:
    game_mode._commentary_on = lambda: commentary
    game_mode.game_profile.current = lambda: ({"id": "stardew"} if profile else None)
    game_mode.game_running = lambda: running


def main() -> int:
    failures = []

    cases = [
        (True, True, True, True, "三个条件都满足才算游戏模式"),
        (True, True, False, False, "游戏没在跑不算"),
        (True, False, True, False, "没选游戏不算"),
        (False, True, True, False, "解说关着不算"),
        (False, False, False, False, "都没有当然不算"),
    ]
    for commentary, profile, running, expect, why in cases:
        set_state(commentary, profile, running)
        got = game_mode.active()
        if got is not expect:
            failures.append(f"{why}：active() 应为 {expect}，实际 {got}")
        if game_mode.cover_allowed() is expect:
            failures.append(f"{why}：cover_allowed 应该是 active 的反面")

    # 理由要能说清楚为什么禁
    set_state(True, True, True)
    if "翻唱" not in game_mode.reason():
        failures.append(f"游戏模式的理由没说翻唱：{game_mode.reason()}")
    set_state(False, True, True)
    if game_mode.reason() != "解说没开":
        failures.append(f"解说关着时理由不对：{game_mode.reason()}")

    # 快照字段齐全
    set_state(True, True, True)
    snap = game_mode.snapshot()
    for key in ("commentary", "game_profile", "game_running", "active", "cover_allowed", "reason"):
        if key not in snap:
            failures.append(f"快照缺字段 {key}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 游戏模式：三条件判断正确，游戏模式下翻唱被禁、理由清楚")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
