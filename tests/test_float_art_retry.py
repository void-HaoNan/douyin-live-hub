"""播放器悬浮窗封面/歌词：首次取图失败会重试，任务快照必须在 refresh 里真正应用。

只跑离屏 Qt 和假 HTTP；不读写真实 data/ 目录，不碰真实气泡，也不启动播放器。
"""
from __future__ import annotations

import base64
import json
import os
import sys
import tempfile
import threading
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication

import player_float


class StopLoop(Exception):
    pass


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


PNG_1PX = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)


def write_cover(directory: str, name: str) -> str:
    path = os.path.join(directory, name)
    with open(path, "wb") as handle:
        handle.write(PNG_1PX)
    return path


def reset_widget(widget) -> None:
    widget._snap = {"state": {}, "progress": {}, "art": (None, None), "art_seq": 0}
    widget._poll_key = ""
    widget._poll_sig = None
    widget._art_tries = 0
    widget._art_retry_at = 0.0
    widget._art_key = ""
    widget._art_seq = 0
    widget._art_applied = 0
    widget.lyric_key = ""
    widget.lyrics = []
    widget.trans = {}
    widget.cover_path = ""
    widget.cover_pix = None


def run_poll(widget, current: dict, iterations: int) -> None:
    responses = []
    for _ in range(iterations):
        responses.append(Response(json.dumps({"current": current}).encode()))
        responses.append(Response(b"{}"))
    calls = {"sleep": 0}

    def stop_sleep(_seconds):
        calls["sleep"] += 1
        if calls["sleep"] >= iterations:
            raise StopLoop()

    with mock.patch("player_float.urllib.request.urlopen", side_effect=responses), \
            mock.patch("player_float.time.sleep", side_effect=stop_sleep):
        try:
            widget._poll_loop()
        except StopLoop:
            pass


def run_polls(widget, currents: list, *, progress_ok: bool = True,
              clock_step: float = 3.0, iterations: int | None = None) -> dict:
    """跑 N 拍轮询；currents 按拍推进，最后一拍重复使用。"""
    iterations = len(currents) if iterations is None else iterations
    calls = {"sleep": 0, "poll": 0}
    clock = {"t": 0.0}

    def fake_urlopen(url, timeout=0):
        if url.startswith(player_float.STATE_URL):
            index = min(calls["poll"], len(currents) - 1)
            calls["poll"] += 1
            return Response(json.dumps({"current": currents[index]}).encode())
        if url.startswith(player_float.PROGRESS_URL):
            if not progress_ok:
                raise OSError("progress down")
            return Response(json.dumps({"elapsed": 7.5, "duration": 100.0}).encode())
        raise AssertionError(url)

    def fake_sleep(_seconds):
        clock["t"] += clock_step
        calls["sleep"] += 1
        if calls["sleep"] >= iterations:
            raise StopLoop()

    with mock.patch("player_float.urllib.request.urlopen", side_effect=fake_urlopen), \
            mock.patch("player_float.time.sleep", side_effect=fake_sleep), \
            mock.patch("player_float.time.monotonic", side_effect=lambda: clock["t"]):
        try:
            widget._poll_loop()
        except StopLoop:
            pass
    return clock


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        cover1 = write_cover(tmp, "cover1.png")
        cover2 = write_cover(tmp, "cover2.png")
        art1 = {"cover": cover1, "lines": [[0, "第一句"]], "trans": [[0, "译一"]]}
        art2 = {"cover": cover2, "lines": [[0, "第二首"]], "trans": [[0, "译二"]]}
        current1 = {"song": "同名", "song_id": "42", "queue_item_id": "task-a"}
        current2 = dict(current1, queue_item_id="task-b")

        app = QApplication.instance() or QApplication([])  # noqa: F841

        with mock.patch.multiple(
                player_float.PlayerFloat,
                _restore_geometry=lambda self: None,
                _save_geometry=lambda self: None,
                _mark_alive=lambda self: None,
                _mark_closed=lambda self: None,
        ), mock.patch.object(player_float, "cover_mode", lambda: "square"):
            with mock.patch.object(player_float.PlayerFloat, "_poll_loop", lambda self: None):
                widget = player_float.PlayerFloat()
            reset_widget(widget)
            results = [None, art1, art2]

            def fetch(_current):
                fetch.calls += 1
                return results[min(fetch.calls - 1, len(results) - 1)]

            fetch.calls = 0
            widget._fetch_art = fetch

            # 第一轮：首次取图失败，第二拍必须重试并成功。
            run_poll(widget, current1, 2)
            if fetch.calls != 2:
                failures.append(f"首次失败后没有重试：fetch 调用 {fetch.calls} 次（应为 2）")
            if widget._poll_key != "task-a":
                failures.append(f"成功后没有记录 queue_item_id 任务键：{widget._poll_key!r}")
            snapshot = widget._snap.get("art") or (None, None)
            if snapshot != ("task-a", art1):
                failures.append(f"成功封面没有按任务键写入快照：{snapshot!r}")
            if widget.lyrics:
                failures.append("轮询线程不应直接改界面歌词，应用应发生在 refresh")

            # 快照里有图不等于界面拿到了：refresh 必须按同一个任务键应用。
            widget.refresh()
            if widget._art_key != "task-a":
                failures.append(f"refresh 没有认下任务快照：_art_key={widget._art_key!r}")
            if widget.lyrics != art1["lines"]:
                failures.append(f"refresh 后歌词没有应用：{widget.lyrics!r}")
            if widget.trans != {0: "译一"}:
                failures.append(f"refresh 后译文没有应用：{widget.trans!r}")
            if widget.cover_path != cover1:
                failures.append(f"refresh 后封面路径没有应用：{widget.cover_path!r}")
            if widget.cover_pix is None or widget.cover_pix.isNull():
                failures.append("refresh 后封面没有真正加载成 QPixmap")
            line, trans = widget._lyric_pair()
            if (line, trans) != ("第一句", "译一"):
                failures.append(f"界面当前歌词不是新任务的：{(line, trans)!r}")

            # 第二轮：同一首歌重新排队也会换 queue_item_id，必须重新取图并应用。
            run_poll(widget, current2, 1)
            if fetch.calls != 3:
                failures.append(f"同歌换任务键后没有重新取图：fetch 调用 {fetch.calls} 次（应为 3）")
            if widget._poll_key != "task-b":
                failures.append(f"新任务成功后没有更新轮询键：{widget._poll_key!r}")
            snapshot = widget._snap.get("art") or (None, None)
            if snapshot != ("task-b", art2):
                failures.append(f"新任务封面没有写入快照：{snapshot!r}")
            widget.refresh()
            if widget._art_key != "task-b":
                failures.append(f"refresh 没有换成新任务封面：_art_key={widget._art_key!r}")
            if widget.lyrics != art2["lines"]:
                failures.append(f"新任务歌词没有应用：{widget.lyrics!r}")
            if widget.trans != {0: "译二"}:
                failures.append(f"新任务译文没有应用：{widget.trans!r}")
            if widget.cover_path != cover2:
                failures.append(f"新任务封面路径没有应用：{widget.cover_path!r}")
            line, trans = widget._lyric_pair()
            if (line, trans) != ("第二首", "译二"):
                failures.append(f"界面当前歌词没有换成新任务：{(line, trans)!r}")

            # 第三轮：/art 网络等待期间，/state 和 /progress 必须先落到快照。
            reset_widget(widget)
            art_entered = threading.Event()
            art_release = threading.Event()

            def slow_fetch(_current):
                art_entered.set()
                art_release.wait(2)
                return art1

            widget._fetch_art = slow_fetch

            def state_and_progress(url, timeout=0):
                if url.startswith(player_float.STATE_URL):
                    return Response(json.dumps({"current": current1}).encode())
                if url.startswith(player_float.PROGRESS_URL):
                    return Response(json.dumps({"elapsed": 7.5, "duration": 100.0}).encode())
                raise AssertionError(url)

            def stop_sleep(_seconds):
                raise StopLoop()

            def run_loop():
                try:
                    widget._poll_loop()
                except StopLoop:
                    pass

            with mock.patch("player_float.urllib.request.urlopen", side_effect=state_and_progress), \
                    mock.patch("player_float.time.sleep", side_effect=stop_sleep):
                worker = threading.Thread(target=run_loop)
                worker.start()
                if not art_entered.wait(2):
                    failures.append("没有进入 /art 等待阶段，无法验证轮询更新顺序")
                else:
                    snap = widget._snap
                    got_current = (snap.get("state") or {}).get("current") or {}
                    if got_current.get("queue_item_id") != "task-a":
                        failures.append("art 等待期间 /state 没有先落快照")
                    if float((snap.get("progress") or {}).get("elapsed") or 0) != 7.5:
                        failures.append("art 等待期间 /progress 没有先落快照")
                art_release.set()
                worker.join(3)
                if worker.is_alive():
                    failures.append("art 等待测试的轮询线程没有退出")

            # 第四轮：/progress 拉取失败时保留上一拍进度，不能归零。
            reset_widget(widget)
            widget._snap["progress"] = {"elapsed": 42.0, "duration": 180.0}
            widget._fetch_art = lambda _current: None
            run_polls(widget, [current1], progress_ok=False)
            progress = widget._snap.get("progress") or {}
            if float(progress.get("elapsed") or 0) != 42.0:
                failures.append(f"进度请求失败后清零了：{progress!r}")
            widget.refresh()
            if widget.elapsed != 42.0 or widget.duration != 180.0:
                failures.append(f"refresh 后进度被清零：{widget.elapsed}/{widget.duration}")

            # 第五轮：同任务 queue_item_id 不变，平台/真实 ID 后到也要重取并重新应用。
            reset_widget(widget)
            early = {"song": "同名", "queue_item_id": "task-c"}
            late = dict(early, song_id="42", platform="netease",
                        media_id="42", artist="歌手A")
            meta_calls = []

            def fetch_meta(current):
                meta_calls.append(dict(current))
                return art1 if len(meta_calls) == 1 else art2

            widget._fetch_art = fetch_meta
            run_polls(widget, [early])
            widget.refresh()
            run_polls(widget, [late])
            if len(meta_calls) != 2:
                failures.append(f"同任务元数据后到没有重取：{len(meta_calls)} 次（应为 2）")
            widget.refresh()
            if widget.lyrics != art2["lines"] or widget.cover_path != cover2:
                failures.append(f"同任务元数据后到的封面歌词没有应用："
                                f"{widget.cover_path!r} / {widget.lyrics!r}")

            # 第六轮：纯音乐空结果要有界退避，不能每秒无限请求；元数据后到可再取。
            reset_widget(widget)
            pure = {"cover": "", "lines": [], "trans": []}
            pure_calls = {"n": 0}

            def fetch_pure(_current):
                pure_calls["n"] += 1
                return pure

            widget._fetch_art = fetch_pure
            pure_current = {"song": "纯音乐", "queue_item_id": "task-pure"}
            run_polls(widget, [pure_current], iterations=8)
            if pure_calls["n"] > 3:
                failures.append(f"纯音乐重试没有上限：{pure_calls['n']} 次")
            if pure_calls["n"] < 2:
                failures.append(f"纯音乐失败后没有重试：{pure_calls['n']} 次")
            pure_meta = dict(pure_current, song_id="88", platform="netease",
                             media_id="88", artist="歌手A")
            run_polls(widget, [pure_meta])
            if pure_calls["n"] != 4:
                failures.append(f"纯音乐元数据后到没有重新取：{pure_calls['n']} 次（应为 4）")

            # 第七轮：新任务没有封面时不能残留上一首封面。
            reset_widget(widget)
            widget._fetch_art = lambda _current: art1
            run_polls(widget, [current1])
            widget.refresh()
            if widget.cover_path != cover1:
                failures.append("准备阶段没有先显示第一首封面")
            empty_art = {"cover": "", "lines": [[0, "纯音乐"]], "trans": []}
            widget._fetch_art = lambda _current: empty_art
            run_polls(widget, [{"song": "纯音乐", "queue_item_id": "task-d"}])
            widget.refresh()
            if widget.cover_path or widget.cover_pix is not None:
                failures.append(f"新任务无封面仍残留旧封面：{widget.cover_path!r}")
            if widget.lyrics != empty_art["lines"]:
                failures.append(f"新任务纯音乐歌词没有应用：{widget.lyrics!r}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("悬浮窗封面测试通过：失败会重试，queue_item_id 快照在 refresh 后真正应用封面和歌词")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
