"""解析后的歌曲身份必须写回当前项、播放器与续播记录。"""
from __future__ import annotations

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc


def main() -> int:
    failures = []
    original_current = queue_svc._current
    original_player = copy.deepcopy(queue_svc.PLAYER)
    original_resume = copy.deepcopy(queue_svc._resume)
    original_resolve = queue_svc.song_bridge.resolve_song
    original_save = queue_svc.save_state
    saved = []

    async def fake_resolve(_song, artist="", **_kwargs):
        return {"id": "song-123", "media_id": "media-456",
                "platform": "netease", "artist": artist or "真实歌手"}

    try:
        queue_svc.song_bridge.resolve_song = fake_resolve
        queue_svc.save_state = lambda: saved.append("saved")
        current = {"id": 7, "song": "同一首歌", "song_id": "", "mode": "original",
                   "source": "test", "artist": "", "at": 123.0}
        queue_svc._current = current
        queue_svc.PLAYER["item"] = dict(current)
        queue_svc._resume.update({"song": "同一首歌", "song_id": "", "mode": "original"})

        queue_svc._fill_meta_background(dict(current))
        if queue_svc._current.get("song_id") != "song-123":
            failures.append(f"当前项没写回 song_id：{queue_svc._current}")
        if (queue_svc.PLAYER.get("item") or {}).get("song_id") != "song-123":
            failures.append(f"播放器副本没写回 song_id：{queue_svc.PLAYER.get('item')}")
        if queue_svc._resume.get("song_id") != "song-123":
            failures.append(f"续播记录没写回 song_id：{queue_svc._resume}")
        if not saved:
            failures.append("身份补全后没有保存队列状态")

        queue_svc._current.update({"song_id": "new-id", "platform": "new-platform"})
        stale = dict(current)
        stale["id"] = 6
        queue_svc._fill_meta_background(stale)
        if queue_svc._current.get("song_id") != "new-id":
            failures.append("同名旧任务覆盖了新队列项的歌曲 ID")
        if queue_svc._current.get("platform") != "new-platform":
            failures.append("同名旧任务覆盖了新队列项的平台")
    finally:
        queue_svc._current = original_current
        queue_svc.PLAYER.clear()
        queue_svc.PLAYER.update(original_player)
        queue_svc._resume.clear()
        queue_svc._resume.update(original_resume)
        queue_svc.song_bridge.resolve_song = original_resolve
        queue_svc.save_state = original_save

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("歌曲身份测试通过：当前项 / 播放器 / 续播 / 同名旧任务隔离")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
