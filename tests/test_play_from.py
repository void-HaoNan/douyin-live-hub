"""「选中一首就播」的测试：定位进度 + 立刻播（不排队）。

两段：
1. ambient.play_from：按 song_id / index 定位歌单进度，找不到要报错；
2. queue.play_now：清掉背景歌单自己的排队、把这次「停」标成主动停（不算播完），
   然后用 source=ambient 提交这一首。
"""
from __future__ import annotations

import copy
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ambient
import queue_svc

FAILS: list[str] = []
SONGS = [{"name": "甲", "id": "1"}, {"name": "乙", "id": "2"},
         {"name": "丙", "id": "3"}]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def test_play_from() -> None:
    real = copy.deepcopy(ambient.STATE), ambient.save
    try:
        ambient.save = lambda: None
        ambient.STATE.clear()
        ambient.STATE.update({
            "paused": False, "enabled": True, "playlist_id": "P", "name": "歌单P",
            "songs": [dict(song) for song in SONGS], "index": 0, "playing": -1,
            "last": 0.0, "mode": "order", "played": [], "paused_by_exit": False,
            "pending": {}, "progress": {"P": 0},
        })
        ambient._sync_engine()

        print("[1] 按 song_id 选中：进度定位到它")
        info = ambient.play_from(song_id="2")
        check("选中了乙", (info.get("song") or {}).get("name") == "乙", str(info))
        check("进度定位到 1", info.get("index") == 1, str(info.get("index")))
        check("落到了 progress", ambient.STATE["progress"].get("P") == 1,
              str(ambient.STATE["progress"]))

        print("[2] 按 index 选中")
        info = ambient.play_from(index=2)
        check("选中了丙", (info.get("song") or {}).get("name") == "丙", str(info))

        print("[3] 歌不在这个歌单：要报错，不能乱定位")
        info = ambient.play_from(song_id="999")
        check("返回失败", info.get("ok") is False, str(info))

        print("[4] 随机模式下选中：把这首记进本轮已播")
        ambient.STATE["mode"] = "random"
        ambient._sync_engine()
        ambient.play_from(song_id="3")
        check("已播里有丙", "3" in (ambient.STATE.get("played") or []),
              str(ambient.STATE.get("played")))
    finally:
        ambient.STATE.clear()
        ambient.STATE.update(real[0])
        ambient.save = real[1]
        ambient._sync_engine()


def test_play_now() -> None:
    real_submit = queue_svc.submit
    real_stop = queue_svc.stop_playback
    real_save = queue_svc.save_state
    queue_svc.save_state = lambda: None
    calls = []

    def fake_submit(song, user, source, priority, mode="cover", song_id="", artist=""):
        calls.append(f"submit:{song}:{source}")
        queue_svc._queue.append({"id": 3, "song": song, "song_id": song_id,
                                 "source": source, "priority": priority})
        return {"ok": True}

    try:
        queue_svc.stop_playback = lambda: calls.append("stop")
        queue_svc.submit = fake_submit
        queue_svc._SKIPPED["on"] = False
        queue_svc._current = None
        with queue_svc._lock:
            queue_svc._queue[:] = [
                {"id": 1, "song": "旧歌单曲", "source": "ambient", "priority": -100},
                {"id": 2, "song": "观众点的", "source": "douyin", "priority": 100},
            ]
        print("[5] play_now：先停、清掉歌单排队、立刻提交这首")
        result = queue_svc.play_now("乙", "2")
        check("调了 stop", "stop" in calls, str(calls))
        check("用 ambient 源提交了乙", "submit:乙:ambient" in calls, str(calls))
        check("这次停被标成主动停（不算播完）", queue_svc._SKIPPED["on"] is True,
              str(queue_svc._SKIPPED))
        left = [item.get("song") for item in queue_svc._queue]
        check("观众点歌保留、歌单排队清掉", left == ["观众点的", "乙"], str(left))
        check("当前项只由 worker 接管", queue_svc._current is None, str(queue_svc._current))
        check("返回 ok", result.get("ok") is True, str(result))

        class LiveProcess:
            @staticmethod
            def poll():
                return None

        with queue_svc._PLAYER_LOCK:
            queue_svc.PLAYER["proc"] = LiveProcess()
        with queue_svc._lock:
            queue_svc._queue.clear()
            queue_svc._current = None
        if ambient._idle():
            FAILS.append("真实播放器仍存在时，背景歌单被误判为空闲")
        with queue_svc._PLAYER_LOCK:
            queue_svc.PLAYER["proc"] = None
    finally:
        queue_svc.submit = real_submit
        queue_svc.stop_playback = real_stop
        queue_svc.save_state = real_save
        with queue_svc._lock:
            queue_svc._queue[:] = []
            queue_svc._current = None
        queue_svc._SKIPPED["on"] = False


def main() -> int:
    test_play_from()
    test_play_now()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("选中即播测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
