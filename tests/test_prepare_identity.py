from __future__ import annotations

import hashlib
import os
import queue
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc

SOURCE_QUEUE = os.path.join(ROOT, "data", "queue_state.json")


def _source_fingerprint():
    try:
        stat = os.stat(SOURCE_QUEUE)
        with open(SOURCE_QUEUE, "rb") as handle:
            digest = hashlib.sha256(handle.read()).hexdigest()
        return digest, stat.st_mtime_ns
    except FileNotFoundError:
        return None, None


def _run() -> int:
    failures = []
    source_before = _source_fingerprint()
    first = {"queue_item_id": "task-a", "command_id": "cmd-a", "id": 1,
             "song": "同名", "song_id": "42", "artist": "歌手A", "mode": "cover", "at": 1.0}
    second = {"queue_item_id": "task-b", "command_id": "cmd-b", "id": 1,
              "song": "同名", "song_id": "43", "artist": "歌手B", "mode": "cover", "at": 1.0}
    queue_svc._current = first
    queue_svc._queue = [second]
    queue_svc._prepared = {}
    queue_svc._prepare_failed = {}
    queue_svc._prepare_doing = {"song": ""}
    queue_svc._prepare_queue = queue.Queue()
    queue_svc._kick_prepare()
    queued = list(queue_svc._prepare_queue.queue)
    if [item.get("queue_item_id") for item in queued] != ["task-a", "task-b"]:
        failures.append(f"预处理没有按 queue_item_id 隔离同名任务：{queued}")

    queue_svc._current = first
    queue_svc._queue = []
    queue_svc._apply_media_metadata(second, {"id": "43", "platform": "netease", "media_id": "43", "artist": "歌手B"})
    if first.get("song_id") != "42" or first.get("artist") != "歌手A":
        failures.append(f"旧任务元数据覆盖了当前歌曲：{first}")
    queue_svc._apply_media_metadata(first, {"id": "42", "platform": "netease", "media_id": "42", "artist": "歌手A"})
    if first.get("song_id") != "42" or first.get("platform") != "netease":
        failures.append(f"当前任务元数据没有正确更新：{first}")

    class FinishQueue(queue.Queue):
        def get(self, block=True, timeout=None):
            if self.empty():
                raise queue.Empty
            return super().get(block, timeout)

    calls = []

    def fake_cover(song, song_id="", artist=""):
        calls.append((song, song_id, artist))
        return f"/tmp/{song_id}.wav"

    queue_svc._prepare_queue = FinishQueue()
    queue_svc._prepare_queue.put(first)
    queue_svc._prepare_queue.put(second)
    queue_svc._prepared = {}
    queue_svc._prepare_failed = {}
    with mock.patch.object(queue_svc, "cover", side_effect=fake_cover), \
            mock.patch.object(queue_svc.game_mode, "cover_allowed", return_value=True), \
            mock.patch.object(queue_svc, "speech_active", return_value=False), \
            mock.patch.object(queue_svc, "prepare_caption", lambda _song: None), \
            mock.patch.object(queue_svc, "ensure_vram", return_value={"free": 4096, "paused_tts": False}):
        try:
            queue_svc._prepare_worker()
        except queue.Empty:
            pass
    if set(queue_svc._prepared) != {"task-a", "task-b"}:
        failures.append(f"同名任务的预处理成品被合并：{queue_svc._prepared}")
    if calls != [("同名", "42", "歌手A"), ("同名", "43", "歌手B")]:
        failures.append(f"翻唱原唱身份参数串用：{calls}")

    queue_svc._current = None
    queue_svc._queue = [{"queue_item_id": f"fill-{index}", "song": f"填充{index}",
                         "song_id": str(index), "mode": "original", "at": 0.0}
                        for index in range(4)]
    queue_svc._ADMISSION_RESULTS = {}
    queue_svc._REQUEST_TIMES = []
    queue_svc.song_limits.reset()
    with mock.patch.object(queue_svc, "save_state", lambda: None), \
            mock.patch.object(queue_svc, "_record_affinity_fact", lambda *_args: None):
        first_result = queue_svc.submit("同名", "观众", "douyin", 0, "original",
                                        song_id="42", artist="歌手A", command_id="cmd-42",
                                        queue_item_id="queue-42", viewer_key="douyin:u1")
        second_result = queue_svc.submit("同名", "观众", "douyin", 0, "original",
                                         song_id="43", artist="歌手B", command_id="cmd-43",
                                         queue_item_id="queue-43", viewer_key="douyin:u1")
    if not first_result.get("ok") or not second_result.get("ok") or len(queue_svc._queue) != 6:
        failures.append(f"高负载下同名不同 ID 被错误去重：{first_result} / {second_result}")

    if _source_fingerprint() != source_before:
        failures.append(f"测试写到源码 data/queue_state.json：{SOURCE_QUEUE}")

    if failures:
        for item in failures:
            print("FAIL", item)
        return 1
    print("翻唱预处理身份测试通过：任务隔离与异步元数据")
    return 0


def main() -> int:
    old_state = queue_svc.STATE
    with tempfile.TemporaryDirectory(prefix="prepare_identity_") as tmp:
        queue_svc.STATE = os.path.join(tmp, "queue_state.json")
        try:
            return _run()
        finally:
            queue_svc.STATE = old_state


if __name__ == "__main__":
    raise SystemExit(main())
