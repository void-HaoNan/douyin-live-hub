from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import types
import urllib.parse
from types import SimpleNamespace
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import chorus_fetch
import song_bridge
import song_cache
from hub_handlers_media import handle_art
from lib.identity import media_key


class FakeFetcher:
    def __init__(self):
        self.calls = []

    async def fetch_song(self, song_id, out_dir):
        self.calls.append((song_id, out_dir))
        return "/tmp/exact-id.mp3", "", None

    async def close(self):
        return None


class Request:
    def __init__(self, query):
        self.query = query


def main() -> int:
    failures = []
    if media_key("netease", "42", "同名", "歌手A") != "netease:42":
        failures.append("真实 ID 必须保持平台+ID")
    if media_key("netease", "42", "同名", "歌手A") == media_key("netease", "43", "同名", "歌手A"):
        failures.append("同名不同 ID 被合并")
    if media_key("netease", "42", "同名", "歌手A") == media_key("qqmusic", "42", "同名", "歌手A"):
        failures.append("不同平台同 ID 被合并")
    unknown_a = media_key("netease", "", "同名", "歌手A")
    unknown_b = media_key("netease", "", "同名", "歌手B")
    if not unknown_a.startswith("netease:unresolved:") or unknown_a == unknown_b:
        failures.append("未知身份没有隔离或同名不同歌手被合并")
    if song_cache.key_for("", "") != "":
        failures.append("空身份不得生成缓存键")
    if ":" in song_cache.key_for("", "同名", "netease", "歌手A"):
        failures.append("缓存文件名包含 Windows 不允许的冒号")

    fetcher = FakeFetcher()
    netease_module = SimpleNamespace(NeteaseFetcher=mock.Mock(return_value=fetcher))
    router_module = SimpleNamespace(SourceRouter=mock.Mock(side_effect=AssertionError("真实 ID 不应再按歌名路由")))
    with mock.patch.object(song_bridge, "_ensure_plugin_env"), \
            mock.patch.object(song_bridge, "_load_module", side_effect=lambda name, _path: netease_module if name == "netease_fetch" else router_module), \
            mock.patch.object(song_bridge, "_netease_cookie", return_value=""):
        result = asyncio.run(song_bridge.resolve_song("同名", artist="歌手A", song_id="42"))
    if result.get("id") != "42" or result.get("media_id") != "42" or fetcher.calls != [("42", song_bridge.OUT_DIR)]:
        failures.append(f"真实 ID 没有直接取歌：{result} / {fetcher.calls}")

    candidate = SimpleNamespace(id="42", source="netease", artists="歌手A", title="同名")
    router = SimpleNamespace(
        find_song=mock.AsyncMock(return_value=(candidate, "", [])),
        fetch_audio=mock.AsyncMock(),
        close=mock.AsyncMock(),
    )
    router_module = SimpleNamespace(SourceRouter=mock.Mock(return_value=router))
    with mock.patch.object(song_bridge, "_ensure_plugin_env"), \
            mock.patch.object(song_bridge, "_load_module", side_effect=lambda name, _path: netease_module if name == "netease_fetch" else router_module), \
            mock.patch.object(song_bridge, "_netease_cookie", return_value=""):
        result = asyncio.run(song_bridge.resolve_song("同名", artist="歌手A", song_id="42", platform="qqmusic"))
    if result.get("path") or not result.get("error"):
        failures.append("不同平台相同 ID 不应被当作同一首歌返回")
    router.fetch_audio.assert_not_called()

    fetcher = FakeFetcher()
    router_module = SimpleNamespace(SourceRouter=mock.Mock(side_effect=AssertionError("翻唱原唱也不应再按歌名路由")))
    package = types.ModuleType("astrbot_plugin_chorus_cover")
    package.__path__ = []
    with mock.patch.dict(sys.modules, {
        "astrbot_plugin_chorus_cover": package,
        "astrbot_plugin_chorus_cover.netease_fetch": SimpleNamespace(NeteaseFetcher=mock.Mock(return_value=fetcher)),
        "astrbot_plugin_chorus_cover.source_router": router_module,
    }):
        result = asyncio.run(chorus_fetch.fetch("同名", "/tmp", song_id="42", artist="歌手A"))
    if not result.get("ok") or fetcher.calls != [("42", "/tmp")]:
        failures.append(f"翻唱原唱没有按真实 ID 获取：{result} / {fetcher.calls}")

    with mock.patch("hub_handlers_media.queue.current_item", return_value={"queue_item_id": "new-task"}), \
            mock.patch("hub_handlers_media.media._art_and_lyrics_by_id") as fetch_art:
        response = asyncio.run(handle_art(Request({"id": "42", "queue_item_id": "old-task"})))
        stale = json.loads(response.body)
        if not stale.get("stale"):
            failures.append(f"切歌后旧任务封面没有被拒绝：{stale}")
        fetch_art.assert_not_called()
        response = asyncio.run(handle_art(Request({"id": "42", "queue_item_id": "new-task"})))
        current = json.loads(response.body)
        if current.get("queue_item_id") != "new-task":
            failures.append(f"当前封面结果缺少 queue_item_id：{current}")

    # 请求发出时还是旧任务，executor 联网期间切了歌：返回前必须再校验一次。
    fetch_started = threading.Event()
    release_fetch = threading.Event()

    def slow_fetch(_song_id):
        fetch_started.set()
        release_fetch.wait(2)
        return {"cover": "/tmp/old-task.png", "lines": [[0.0, "旧任务"]]}

    async def late_song_change():
        task = asyncio.create_task(handle_art(Request({"id": "42", "queue_item_id": "old-task"})))
        await asyncio.to_thread(fetch_started.wait, 2)
        release_fetch.set()
        return await task

    with mock.patch("hub_handlers_media.queue.current_item",
                    side_effect=[{"queue_item_id": "old-task"}, {"queue_item_id": "new-task"}]), \
            mock.patch("hub_handlers_media.media._art_and_lyrics_by_id", side_effect=slow_fetch):
        response = asyncio.run(late_song_change())
    late = json.loads(response.body)
    if not late.get("stale"):
        failures.append(f"executor 等待期间切歌后仍返回旧任务结果：{late}")

    # 非网易云的真实 media_id 必须走独立参数；网易云 song_id 不能冒充跨平台 ID。
    seen_plugin = {}

    def fake_plugin(query, artist, platform, media_id=""):
        seen_plugin.update({"query": query, "artist": artist,
                            "platform": platform, "media_id": media_id})
        return {"cover": "", "lines": [], "trans": []}

    with mock.patch("hub_handlers_media.queue.current_item", return_value={"queue_item_id": "new-task"}), \
            mock.patch("hub_handlers_media.media._art_from_plugin", side_effect=fake_plugin) as plugin_art:
        asyncio.run(handle_art(Request({"q": "同名", "artist": "歌手A", "platform": "qqmusic",
                                        "id": "2705834100", "media_id": "003ABC",
                                        "queue_item_id": "new-task"})))
        if seen_plugin != {"query": "同名", "artist": "歌手A",
                           "platform": "qqmusic", "media_id": "003ABC"}:
            failures.append(f"跨平台封面没有使用独立 media_id：{seen_plugin}")
        seen_plugin.clear()
        asyncio.run(handle_art(Request({"q": "同名", "artist": "歌手A", "platform": "qqmusic",
                                        "id": "2705834100", "queue_item_id": "new-task"})))
        if seen_plugin.get("media_id") != "":
            failures.append(f"缺 media_id 时把网易云 song_id 当成了跨平台 ID：{seen_plugin}")
        plugin_art.reset_mock()

        with mock.patch("hub_handlers_media.media._art_and_lyrics_by_id",
                        return_value={"cover": "", "lines": [], "trans": []}) as by_id:
            asyncio.run(handle_art(Request({"id": "42", "media_id": "qq-42",
                                            "queue_item_id": "new-task"})))
            by_id.assert_called_once_with("42")

    import player_float

    class ArtResponse:
        def __init__(self, body):
            self.body = body

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

        def read(self):
            return self.body

    seen = []
    with mock.patch("player_float.urllib.request.urlopen",
                    side_effect=lambda url, timeout=0: seen.append(url) or ArtResponse(b'{"lines":[]}')):
        player_float.PlayerFloat._fetch_art({"song": "同名", "song_id": "42", "queue_item_id": "task-a"})
    if not seen or "queue_item_id=task-a" not in seen[0]:
        failures.append(f"悬浮窗没有携带 queue_item_id：{seen}")
    with mock.patch("player_float.urllib.request.urlopen", return_value=ArtResponse(b'{"stale":true}')):
        stale = player_float.PlayerFloat._fetch_art({"song": "同名", "queue_item_id": "old-task"})
    if stale is not None:
        failures.append("悬浮窗接受了过期封面")

    seen.clear()
    with mock.patch("player_float.urllib.request.urlopen",
                    side_effect=lambda url, timeout=0: seen.append(url) or ArtResponse(b'{"lines":[]}')):
        player_float.PlayerFloat._fetch_art({
            "song": "同名", "song_id": "2705834100", "platform": "qqmusic",
            "media_id": "003ABC", "artist": "歌手A", "queue_item_id": "task-a"})
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0]).query)
    if query.get("media_id") != ["003ABC"]:
        failures.append(f"悬浮窗没有把真实 media_id 传给 /art：{query}")
    if "id" in query:
        failures.append(f"非网易云请求把网易云 song_id 当成了跨平台 ID：{query}")

    seen.clear()
    with mock.patch("player_float.urllib.request.urlopen",
                    side_effect=lambda url, timeout=0: seen.append(url) or ArtResponse(b'{"lines":[]}')):
        player_float.PlayerFloat._fetch_art({
            "song": "同名", "song_id": "42", "platform": "netease",
            "media_id": "qq-42", "queue_item_id": "task-a"})
    query = urllib.parse.parse_qs(urllib.parse.urlsplit(seen[0]).query)
    if query.get("id") != ["42"] or "media_id" in query:
        failures.append(f"网易云请求应按 song_id 取封面，不传跨平台 media_id：{query}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("媒体身份测试通过：真实 ID、未知身份、跨平台、取歌与异步回包")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
