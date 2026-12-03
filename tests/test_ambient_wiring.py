"""ambient 与规则引擎的接线测试：起播取哪首、播完怎么推进、下一首怎么走。

规则本体在 playlist_engine（有自己的测试），这里只验：
- _next_song 返回「当前该放的那首」，不是自己再推一步；
- on_played 按模式推进（顺序 → 下一首；循环 → 同一首）；
- skip_current 按模式走（顺序 +1、循环不动、随机换）；
- 切歌单保持播放方式、进度各记各的。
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
SONGS = [{"name": "甲", "id": "1"}, {"name": "乙", "id": "2"},
         {"name": "丙", "id": "3"}, {"name": "丁", "id": "4"}]
OTHER = [{"name": "X1", "id": "11"}, {"name": "X2", "id": "12"}]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def boot(mode: str, pid: str = "A", songs=None) -> None:
    table = songs or SONGS
    ambient.STATE.clear()
    ambient.STATE.update({
        "paused": False, "enabled": True, "playlist_id": "", "name": "", "songs": [],
        "index": 0, "playing": -1, "last": 0.0, "mode": mode, "played": [],
        "paused_by_exit": False, "pending": {}, "progress": {},
    })
    ambient._sync_engine()
    ambient.preview = lambda raw: {"ok": True, "id": str(raw), "name": "歌单" + str(raw),
                                   "count": 4}
    ambient._songs = lambda raw: [dict(song) for song in
                                  (table if str(raw) == pid else OTHER)]
    ambient.apply(playlist=pid)


def main() -> int:
    real = (copy.deepcopy(ambient.STATE), ambient.save, ambient.load,
            getattr(ambient, "preview", None), getattr(ambient, "_songs", None))
    try:
        ambient.save = lambda: None
        ambient.load = lambda: None

        print("[1] 顺序：起播取第一首，播完推进到第二首")
        boot("order")
        first = ambient._next_song()
        check("起播是甲", first.get("name") == "甲", str(first))
        ambient.on_played({"song": "甲", "song_id": "1"})
        second = ambient._next_song()
        check("播完接着乙", second.get("name") == "乙", str(second))

        print("[2] 循环：播完还是同一首")
        boot("loop")
        check("起播是甲", ambient._next_song().get("name") == "甲")
        ambient.on_played({"song": "甲", "song_id": "1"})
        check("播完还是甲", ambient._next_song().get("name") == "甲")

        print("[3] 循环：手动下一首还是这首")
        boot("loop")
        ambient._next_song()
        ambient.skip_current()
        check("手动下一首仍是甲", ambient._next_song().get("name") == "甲")

        print("[4] 顺序：手动下一首往后走")
        boot("order")
        ambient._next_song()
        ambient.skip_current()
        check("手动下一首是乙", ambient._next_song().get("name") == "乙")

        print("[5] 顺序播到底回第一首")
        boot("order")
        for name in ("甲", "乙", "丙", "丁"):
            ambient._next_song()
            ambient.on_played({"song": name, "song_id": str("甲乙丙丁".index(name) + 1)})
        check("丁之后回到甲", ambient._next_song().get("name") == "甲",
              str(ambient._next_song()))

        print("[6] 切歌单：播放方式不变，各记各的进度")
        boot("order", "A")
        ambient._next_song()
        ambient.on_played({"song": "甲", "song_id": "1"})     # A 进度走到乙
        ambient.apply(playlist="B")
        check("切到 B 还是顺序", ambient.STATE["mode"] == "order", ambient.STATE["mode"])
        check("B 从第一首开始", ambient._next_song().get("name") == "X1")
        ambient.on_played({"song": "X1", "song_id": "11"})    # B 进度走到 X2
        ambient.apply(playlist="A")
        check("切回 A 接着乙", ambient._next_song().get("name") == "乙")

        print("[7] 随机：起播会被记进已播，下一首不重复")
        boot("random")
        first = ambient._next_song().get("name")
        check("已播列表有它", bool(ambient.STATE["played"]), str(ambient.STATE["played"]))
        ambient.on_played({"song": first, "song_id": ""})
        second = ambient._next_song().get("name")
        check("下一首不是同一首", second != first, f"{first} → {second}")
    finally:
        (ambient.STATE.clear(), ambient.STATE.update(real[0]))
        ambient.save, ambient.load = real[1], real[2]
        if real[3] is not None:
            ambient.preview = real[3]
        if real[4] is not None:
            ambient._songs = real[4]

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("ambient 接线测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
