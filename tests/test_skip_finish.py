"""「手动跳过」不能当成「自然播完」的回归测试。

背景（2026-11-10 现场）：顺序播放时每点一次「下一首」中间隔一首、循环模式不单曲循环。
根因是 queue 的 worker 在 play() 返回后一律通知背景歌单「这首播完了」，
可被「下一首」杀掉的那首也会返回；背景歌单的游标于是被按「刚播完的这首」拉回去，
和 ambient._next_song 的推进互相踩。

这个测试钉住两件事：
1. 跳过时不通知、也不预取；
2. 自然播完时照旧通知 + 预取，而且标记会被清掉（不会污染下一首）。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import queue_svc

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def main() -> int:
    calls: list[str] = []
    real = (queue_svc._notify_ambient_played, queue_svc._prefetch_next)
    try:
        queue_svc._notify_ambient_played = lambda item: calls.append("notify:" + str(item.get("song")))
        queue_svc._prefetch_next = lambda song: calls.append("prefetch:" + str(song))

        print("[1] 手动跳过：不当成播完")
        queue_svc._SKIPPED["on"] = True
        queue_svc._finish_item({"song": "被跳过的那首"})
        check("没通知背景歌单", not any(c.startswith("notify") for c in calls), str(calls))
        check("没预取", not any(c.startswith("prefetch") for c in calls), str(calls))
        check("标记已清掉", queue_svc._SKIPPED["on"] is False, str(queue_svc._SKIPPED))

        print("[2] 自然播完：照旧通知 + 预取")
        calls.clear()
        queue_svc._finish_item({"song": "自然播完的那首"})
        check("通知了背景歌单", calls == ["prefetch:自然播完的那首", "notify:自然播完的那首"],
              str(calls))

        print("[3] 跳过之后的下一次自然播完不会被误伤")
        calls.clear()
        queue_svc._SKIPPED["on"] = True
        queue_svc._finish_item({"song": "A"})
        queue_svc._finish_item({"song": "B"})
        check("只通知了 B", [c for c in calls if c.startswith("notify")] == ["notify:B"], str(calls))
    finally:
        queue_svc._notify_ambient_played, queue_svc._prefetch_next = real
        queue_svc._SKIPPED["on"] = False

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("跳过/播完 判定测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
