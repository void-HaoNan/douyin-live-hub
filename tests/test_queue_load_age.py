"""待播队列重启恢复：太旧的测试歌不能再被捞回来。

现场（2026-11-10）：用户在「数字 1-100」歌单里，突然听到一首歌单外的日语歌
《ただ君に晴れ》。查日志它不是背景歌单播的（背景歌单每首都有「自动播放」），
而是 queue_state.json 里早期会话残留的点歌，被 load_queue 无脑恢复后放了一次。

- 6 小时内的点歌照常恢复（重启不丢观众点的歌）；
- 超过 6 小时的丢掉，并记一行日志说明丢了几首、最旧的是哪首；
- 没有 at 字段的老数据也按过期处理。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time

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
    real_state = queue_svc.STATE
    # 先写好文件、关掉，再让被测的 load_queue 自己打开它，所以不能一直握着句柄
    handle = tempfile.NamedTemporaryFile(  # noqa: SIM115
        "w", suffix=".json", delete=False, encoding="utf-8")
    now = time.time()
    json.dump({
        "current": None,
        "queue": [
            {"id": 1, "song": "刚点的歌", "at": now - 60, "source": "douyin"},
            {"id": 2, "song": "两小时前点的", "at": now - 2 * 3600, "source": "douyin"},
            {"id": 3, "song": "ただ君に晴れ", "at": now - 30 * 3600, "source": "console"},
            {"id": 4, "song": "没有时间的旧数据"},
        ],
        "resume": {},
    }, handle, ensure_ascii=False)
    handle.close()
    try:
        queue_svc.STATE = handle.name
        with queue_svc._lock:
            queue_svc._queue = []
        count = queue_svc.load_queue()
        songs = [item.get("song") for item in queue_svc._queue]

        print("[1] 6 小时内的保留")
        check("刚点的还在", "刚点的歌" in songs, str(songs))
        check("两小时前的还在", "两小时前点的" in songs, str(songs))

        print("[2] 过期的丢掉")
        check("30 小时前的日语歌被清掉", "ただ君に晴れ" not in songs, str(songs))
        check("没有时间的旧数据被清掉", "没有时间的旧数据" not in songs, str(songs))
        check("只恢复了两首", count == 2, str(songs))
    finally:
        queue_svc.STATE = real_state
        with queue_svc._lock:
            queue_svc._queue = []
        try:
            os.unlink(handle.name)
        except OSError:
            pass

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("待播队列恢复：过期条目会被清掉")
    return 0


if __name__ == "__main__":
    sys.exit(main())
