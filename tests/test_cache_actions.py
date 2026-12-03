from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from console_settings import _cache_error_text
from hub_handlers_media import handle_cache_clear, handle_cache_stats
from lib import media_cache


class Request:
    def __init__(self, kind):
        self.kind = kind

    async def json(self, **_kwargs):
        return {"kind": self.kind}


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        song_dirs = []
        for name in ("songs", "songs_netease", "songs_plugin"):
            folder = root / name
            folder.mkdir()
            (folder / "audio.mp3").write_bytes(b"x" * 100)
            song_dirs.append(str(folder))
        cover = root / "songs_chorus"
        cover.mkdir()
        (cover / "voice.wav").write_bytes(b"x" * 200)
        outside = root / "keep.txt"
        outside.write_text("不要删除", encoding="utf-8")
        media_cache.SONG_DIRS = tuple(song_dirs)
        media_cache.COVER_DIRS = (str(cover),)

        stats = media_cache.stats()
        if stats["songs"]["count"] != 3 or stats["covers"]["count"] != 1:
            failures.append(f"缓存统计错误：{stats}")
        response = asyncio.run(handle_cache_stats(None))
        if not json.loads(response.body)["ok"]:
            failures.append("缓存统计接口不应失败")

        with mock.patch("hub_handlers_media.queue.player_playing", return_value=True):
            response = asyncio.run(handle_cache_clear(Request("songs")))
            if response.status != 409 or (cover / "voice.wav").exists() is False:
                failures.append("播放中清理应拒绝且不得删除文件")
        if not all((Path(folder) / "audio.mp3").exists() for folder in song_dirs):
            failures.append("播放中普通歌曲文件被误删")

        with mock.patch("hub_handlers_media.queue.player_playing", return_value=False), \
                mock.patch("hub_handlers_media.queue._preparing", {"song": ""}):
            response = asyncio.run(handle_cache_clear(Request("songs")))
        result = json.loads(response.body)
        if not result.get("ok") or result.get("cleared") != 3 or result.get("freed_bytes") != 300:
            failures.append(f"普通歌曲清理结果错误：{result}")
        if any((Path(folder) / "audio.mp3").exists() for folder in song_dirs):
            failures.append("普通歌曲缓存未清空")
        if not (cover / "voice.wav").exists():
            failures.append("清理普通歌曲时误删翻唱缓存")
        if not outside.exists():
            failures.append("清理越过了专用缓存目录")

        with mock.patch("hub_handlers_media.queue.player_playing", return_value=False), \
                mock.patch("hub_handlers_media.queue._preparing", {"song": ""}):
            response = asyncio.run(handle_cache_clear(Request("covers")))
        result = json.loads(response.body)
        if not result.get("ok") or result.get("cleared") != 1 or result.get("freed_bytes") != 200:
            failures.append(f"翻唱歌曲清理结果错误：{result}")
        if (cover / "voice.wav").exists():
            failures.append("翻唱歌曲缓存未清空")

        try:
            media_cache.clear_cache("unknown")
        except ValueError:
            pass
        else:
            failures.append("未知缓存类型必须拒绝")

    if _cache_error_text(Exception("HTTP Error 409: Conflict")) != "正在播放或准备翻唱，请先暂停后再清理缓存":
        failures.append("409 应显示可理解的暂停清理原因")
    if _cache_error_text(Exception("disk full")) != "清理失败：disk full":
        failures.append("非忙碌错误应保留原始原因")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("缓存清理测试通过：分类统计、独立清理、忙碌拒绝、目录边界")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
