"""歌单引擎的规则测试：三模式 × 自然播完/手动下一首 + 切歌单 + 播到底。

规则见 playlist_engine.py 顶部（用户 2026-11-10 定的）。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import playlist_engine as engine

FAILS: list[str] = []

SONGS = [{"name": "甲", "id": "1"}, {"name": "乙", "id": "2"},
         {"name": "丙", "id": "3"}, {"name": "丁", "id": "4"}]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def fresh(mode: str = "order", pid: str = "A", songs=None) -> dict:
    state = engine.new_state()
    state["mode"] = mode
    engine.switch_playlist(state, pid, "歌单" + pid, songs or SONGS)
    return state


def names(state: dict, steps: int = 6) -> list[str]:
    """先放当前这首，再一首首往后（模拟自然播完）。"""
    out = [engine.current_song(state).get("name", "")]
    for _ in range(steps - 1):
        row = engine.advance(state, natural=True)
        if not row:
            break
        out.append(row["song"]["name"])
    return out


def main() -> int:
    print("[1] 顺序：自然播完一首首往后，播到底回第一首")
    state = fresh("order")
    check("序列 甲→乙→丙→丁→甲→乙", names(state) == ["甲", "乙", "丙", "丁", "甲", "乙"],
          str(names(fresh("order"))))

    print("[2] 循环：自然播完一直重复当前这首")
    state = fresh("loop")
    seq = names(state)
    check("一直是甲", seq == ["甲"] * 6, str(seq))

    print("[3] 循环：手动下一首还是这首（从头再放一遍）")
    state = fresh("loop")
    row = engine.advance(state, natural=False)
    check("还是甲", row["song"]["name"] == "甲", str(row))

    print("[3b] 上一首：按列表退一首，开头回最后一首")
    state = fresh("order")
    engine.advance(state, natural=True)
    engine.advance(state, natural=True)          # 播到丙（下标 2）
    prev = engine.previous(state)
    check("退到乙", prev["song"]["name"] == "乙", str(prev))
    row = engine.previous(state)
    check("再退到甲", row["song"]["name"] == "甲", str(row))
    row = engine.previous(state)
    check("开头再退回丁", row["song"]["name"] == "丁", str(row))

    print("[4] 随机：一轮不重复（4 首里出 4 个不同的）")
    state = fresh("random")
    seq = [engine.advance(state, natural=True)["song"]["name"] for _ in range(4)]
    check("四首各一次", sorted(seq) == sorted(["甲", "乙", "丙", "丁"]), str(seq))
    print("[4b] 随机：一轮播完重开一轮")
    more = [engine.advance(state, natural=True)["song"]["name"] for _ in range(2)]
    check("继续有歌且不空", len(more) == 2 and all(more), str(more))

    print("[5] 切歌单：播放方式不变、各记各的进度")
    state = fresh("order", "A")
    engine.advance(state, natural=True)          # A：播到 2
    engine.advance(state, natural=True)          # A：播到 3
    check("A 当前是丙", state["songs"][engine.current_index(state)]["name"] == "丙",
          str(engine.current_index(state)))
    engine.switch_playlist(state, "B", "歌单B", [{"name": "X", "id": "9"}])
    check("切到 B 后还是顺序", engine.normalize(state["mode"]) == "order", state["mode"])
    check("B 从第一首开始", engine.current_index(state) == 0, str(engine.current_index(state)))
    engine.switch_playlist(state, "A", "歌单A", SONGS)
    check("切回 A 接着丙", state["songs"][engine.current_index(state)]["name"] == "丙",
          str(engine.current_index(state)))

    print("[6] 切模式：以正在放的这首为基准（别跳回旧位置）")
    state = fresh("order")
    engine.advance(state, natural=True)          # 播到乙（下标 1）
    engine.advance(state, natural=True)          # 播到丙（下标 2）
    engine.set_mode(state, "loop", current=2)
    check("切循环锁定当前这首（丙）", engine.current_index(state) == 2,
          str(engine.current_index(state)))
    engine.set_mode(state, "random", current=2)
    check("切随机把当前这首记进已播", state["played"] == ["3"], str(state["played"]))
    engine.set_mode(state, "order", current=2)
    check("切顺序停在当前这首", engine.current_index(state) == 2,
          str(engine.current_index(state)))
    row = engine.advance(state, natural=True)
    check("下一首是丁", row["song"]["name"] == "丁", str(row))

    print("[7] 空歌单不出歌")
    empty = engine.new_state()
    check("空歌单返回空", engine.advance(empty, natural=True) == {}, "应该为空")

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("歌单引擎规则全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
