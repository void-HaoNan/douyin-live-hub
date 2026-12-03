"""预取选歌的测试：它只用来提前缓存音频，不改播放状态。

新规则（2026-11-10）：进度的推进只有两个入口——自然播完（on_played）和
手动下一首（skip_current）。预取只是「猜下一首是谁、先把音频拉下来」，
猜错也不影响正确性，所以不再用 pending 强制对齐。

- 顺序：预取的应该是列表里的下一首；
- 循环：预取的是当前这首（单曲循环，下一首就是它自己）；
- 随机：预取的一首在列表里，且不改「本轮已播」。
"""
from __future__ import annotations

import copy
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ambient

FAILS: list[str] = []
SONGS = [{"id": "1", "name": "晴天"}, {"id": "2", "name": "起风了"},
         {"id": "3", "name": "七里香"}, {"id": "4", "name": "稻香"}]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def boot(mode: str, index: int) -> None:
    ambient.STATE.clear()
    ambient.STATE.update({
        "paused": False, "enabled": True, "playlist_id": "P", "name": "测试",
        "songs": [dict(song) for song in SONGS], "index": index, "playing": index,
        "last": 0.0, "mode": mode, "played": [], "paused_by_exit": False,
        "pending": {}, "progress": {"P": index},
    })
    ambient._sync_engine()


def main() -> int:
    real = copy.deepcopy(ambient.STATE)
    try:
        print("[1] 顺序：预取下一首，不改状态")
        boot("order", 1)
        peeked = ambient.peek_next()
        check("预取到《七里香》", peeked.get("name") == "七里香", str(peeked))
        check("进度没被改", ambient.STATE["index"] == 1, str(ambient.STATE["index"]))

        print("[2] 循环：预取当前这首")
        boot("loop", 1)
        peeked = ambient.peek_next()
        check("预取到《起风了》", peeked.get("name") == "起风了", str(peeked))

        print("[3] 随机：预取一首在列表里，且不记入已播")
        boot("random", 0)
        peeked = ambient.peek_next()
        names = [song["name"] for song in SONGS]
        check("预取的是列表里的歌", peeked.get("name") in names, str(peeked))
        check("没污染已播列表", ambient.STATE["played"] == [], str(ambient.STATE["played"]))

        print("[4] 空歌单：预取返回空")
        ambient.STATE["songs"] = []
        ambient._sync_engine()
        check("返回空", ambient.peek_next() == {}, "应该为空")
    finally:
        ambient.STATE.clear()
        ambient.STATE.update(real)
        ambient._sync_engine()

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("预取测试通过：只缓存、不改状态")
    return 0


if __name__ == "__main__":
    sys.exit(main())
