"""控制台媒体任务身份：/art 必须带当前任务键和真实 media_id，迟到回包不得落盘。

用离屏 Qt、假 HTTP、假线程和临时目录里的 1px 图片，不读写真实 data/，
不启动播放器、不碰真实队列和窗口。
"""
from __future__ import annotations

import contextlib
import logging
import os
import sys
import tempfile
import time as real_time
import urllib.parse
from types import SimpleNamespace

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPixmap
from PySide6.QtWidgets import QApplication


def _load_console(tmp: str):
    """加载控制台模块，但把主题/配置/日志/崩溃钩子都挡在真实 data/ 之外。"""
    import logger

    logger.LOG_DIR = os.path.join(tmp, "logs")
    logger.LOG_FILE = os.path.join(logger.LOG_DIR, "runtime.log")

    import config

    config.load = dict

    import console_state

    console_state.load_theme = dict

    import lib.theme

    lib.theme.accent = lambda: "#39c5bb"
    lib.theme.values = dict

    import lib.crashlog

    lib.crashlog.install = lambda *_args, **_kwargs: None

    import importlib.util

    path = os.path.join(ROOT, "控制台.py")
    spec = importlib.util.spec_from_file_location("console_media_identity_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["console_media_identity_under_test"] = module
    spec.loader.exec_module(module)
    module.HERE = tmp  # _swallowed 只在异常时写，但仍指到临时目录
    return module


class _Label:
    def __init__(self):
        self.visible = True
        self.text = ""

    def setVisible(self, value):
        self.visible = bool(value)

    def setText(self, value):
        self.text = str(value)

    def setHtml(self, value):
        self.text = str(value)

    def setStyleSheet(self, value):
        self.style = str(value)


class _Cover(_Label):
    def __init__(self):
        super().__init__()
        self.pixmap = None

    def setPixmap(self, pixmap):
        self.pixmap = pixmap


class _Progress:
    def __init__(self):
        self.visible = False
        self.value = 0

    def setVisible(self, value):
        self.visible = bool(value)

    def setValue(self, value):
        self.value = int(value)


class _Signal:
    def __init__(self, callback):
        self.callback = callback

    def emit(self):
        self.callback()


class _InlineThread:
    """_tick 里起的取图线程改成同步执行，测试不跟线程赛跑。"""

    def __init__(self, target=None, args=(), daemon=None, **_kwargs):
        self.target = target
        self.args = tuple(args or ())
        self.daemon = daemon

    def start(self):
        if self.target is not None:
            self.target(*self.args)


def make_host(module):
    host = SimpleNamespace()
    host._stamp_checked = True
    host._now = {}
    host._notice_id = 0
    host._pending = 0
    host._service_cache = None
    host.rows = []
    host._ambient_ticks = 0
    host._usage_want_refresh = False
    host._lyrics = []
    host._trans = []
    host._lyric_song = ""
    host._lyric_start = 0.0
    host._cover_key = ""
    host._cover_cache = {}
    host._cover_source = None
    host._cover_image = None
    host._cover_image_task = ""
    host._cover_task = ""
    host._cover_try = 0.0
    host._art_task = ""
    host._elapsed = 0.0
    host._progress_cache = {}
    host.song = _Label()
    host.meta = _Label()
    host.lyric = _Label()
    host.cover = _Cover()
    host.progress = _Progress()
    host._cover_arrived = _Signal(lambda: module.PlaybackMixin._apply_cover_now(host))

    def _sync_spend_label():
        return None

    def _render_boot_progress():
        return None

    def _apply_ambient(_data):
        return None

    def _set_status(_text):
        return None

    def _apply_cover_theme(_image):
        return None

    def _rounded_cover(source, _angle=0.0):
        return source

    def _tick_lyric():
        return None

    def _fetch_art(*args, **kwargs):
        return module.Console._fetch_art(host, *args, **kwargs)

    def _tick():
        return module.Console._tick(host)

    def _task_key(current):
        return module.Console._task_key(current)

    def _art_task_is_current(task_key):
        return module.Console._art_task_is_current(host, task_key)

    host._sync_spend_label = _sync_spend_label
    host._render_boot_progress = _render_boot_progress
    host._apply_ambient = _apply_ambient
    host._set_status = _set_status
    host._apply_cover_theme = _apply_cover_theme
    host._rounded_cover = _rounded_cover
    host._tick_lyric = _tick_lyric
    host._fetch_art = _fetch_art
    host._tick = _tick
    host._task_key = _task_key
    host._art_task_is_current = _art_task_is_current
    return host


@contextlib.contextmanager
def fake_runtime(module, responder):
    calls = []
    real_get = module.get_json
    real_threading = module.threading
    real_time_module = module.time

    def get_json(url, *_args, **_kwargs):
        calls.append(url)
        return responder(url, len(calls))

    module.get_json = get_json
    module.threading = SimpleNamespace(Thread=_InlineThread)
    module.time = SimpleNamespace(time=real_time.time, sleep=lambda *_args: None)
    try:
        yield calls
    finally:
        module.get_json = real_get
        module.threading = real_threading
        module.time = real_time_module


def query(url: str) -> dict:
    return {key: values[-1] for key, values in urllib.parse.parse_qs(
        urllib.parse.urlparse(url).query).items()}


def make_png(path: str) -> str:
    image = QImage(2, 2, QImage.Format_RGB32)
    image.fill(Qt.red)
    image.save(path, "PNG")
    return path


def close_test_logs() -> None:
    """logger 的 FileHandler 会占住临时目录里的 runtime.log，Windows 删不掉。"""
    for name in list(logging.Logger.manager.loggerDict):
        if not str(name).startswith("pymss."):
            continue
        logger = logging.getLogger(name)
        for handler in list(logger.handlers):
            logger.removeHandler(handler)
            handler.close()


def main() -> int:
    failures = []

    def check(condition, message):
        if not condition:
            failures.append(message)

    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        app = QApplication.instance() or QApplication([])  # noqa: F841
        module = _load_console(tmp)
        cover_path = make_png(os.path.join(tmp, "cover.png"))
        old_pix = QPixmap.fromImage(QImage(cover_path))

        # 1) 快照必须保留完整当前任务字段，而不只是界面要显示的那几个。
        host = make_host(module)
        snapshot = {
            "state": {"current": {
                "song": "同名", "song_id": "111", "artist": "歌手",
                "platform": "netease", "media_id": "111", "queue_item_id": "task-1",
                "mode": "cover", "command_id": "cmd-1", "source": "plugin",
                "lyric_start": 12.5,
            }, "paused": False},
            "now": {}, "player": {"playing": True, "paused": False},
        }
        view = module.Console._snapshot_now(host, snapshot)
        for key, expected in (("queue_item_id", "task-1"), ("platform", "netease"),
                              ("media_id", "111"), ("song_id", "111"),
                              ("artist", "歌手"), ("mode", "cover"),
                              ("command_id", "cmd-1")):
            check(view.get(key) == expected,
                  f"快照丢了当前任务字段 {key}：{view.get(key)!r}（应 {expected!r}）")

        # 2) 非网易云必须用真实 media_id 取图，不能把网易云 song_id 当它的 ID。
        host = make_host(module)
        host._now = module.Console._snapshot_now(host, {
            "state": {"current": {
                "song": "同名", "song_id": "999", "artist": "歌手",
                "platform": "kuwo", "media_id": "kw-123", "queue_item_id": "task-kuwo",
                "source": "plugin",
            }, "paused": False},
            "now": {}, "player": {"playing": True, "paused": False},
        })
        with fake_runtime(module, lambda _url, _n: {"lines": [[0, "新词"]], "trans": []}) as calls:
            host._tick()
        params = [query(url) for url in calls]
        check(bool(params), "非网易云任务没有发出 /art 请求")
        for item in params:
            check(item.get("queue_item_id") == "task-kuwo",
                  f"非网易云 /art 没带当前 queue_item_id：{item}")
            check(item.get("id") == "kw-123",
                  f"非网易云 /art 没用真实 media_id：{item}")
            check(item.get("media_id") == "kw-123",
                  f"非网易云 /art 没带独立 media_id 参数：{item}")
            check(item.get("id") != "999",
                  f"非网易云 /art 误用了网易云 song_id：{item}")
            check(item.get("platform") == "kuwo", f"非网易云 /art 丢了 platform：{item}")

        # 2b) 网易云精确版本走 id，不要退化成 q 搜索；同样要带任务键。
        host = make_host(module)
        host._now = module.Console._snapshot_now(host, {
            "state": {"current": {
                "song": "同名", "song_id": "111", "artist": "歌手",
                "platform": "netease", "media_id": "111", "queue_item_id": "task-ne",
                "source": "plugin",
            }, "paused": False},
            "now": {}, "player": {"playing": True, "paused": False},
        })
        with fake_runtime(module, lambda _url, _n: {"lines": [[0, "词"]], "trans": []}) as calls:
            host._tick()
        params = [query(url) for url in calls]
        check(bool(params) and params[0].get("id") == "111",
              f"网易云精确版本没用 song_id 取图：{params}")
        check(params and params[0].get("media_id") == "111",
              f"网易云精确版本没带独立 media_id：{params}")
        check(params and params[0].get("queue_item_id") == "task-ne",
              f"网易云精确版本 /art 没带 queue_item_id：{params}")
        check(params and "q" not in params[0],
              f"网易云精确版本退回了按歌名搜索：{params}")

        # 3) 精确版本没歌词时，不能退回只按歌名搜索。
        host = make_host(module)
        host._now = {
            "song": "同名", "song_id": "999", "artist": "歌手",
            "platform": "kuwo", "media_id": "kw-123", "queue_item_id": "task-kuwo",
            "paused": False, "playing": True, "preparing": {}, "notice": {}, "offset": 0.0,
        }
        with fake_runtime(module, lambda _url, _n: {"lines": [], "trans": []}) as calls:
            host._tick()
        params = [query(url) for url in calls]
        check(len(params) == 3, f"精确版本取图应重试 3 次，实际 {len(params)} 次")
        for item in params:
            check(item.get("id") == "kw-123",
                  f"精确版本回包为空后退回了按歌名搜索：{item}")
            check(item.get("queue_item_id") == "task-kuwo",
                  f"精确版本重试丢了 queue_item_id：{item}")

        # 3b) 没有 ID 时仍可按歌名+歌手查，并在没歌词时退回只按歌名搜索；
        #     每一步都必须带 queue_item_id，别为了精确版本把普通路径也堵死。
        host = make_host(module)
        host._now = {
            "song": "同名", "artist": "歌手", "queue_item_id": "task-name",
            "paused": False, "playing": True, "preparing": {}, "notice": {}, "offset": 0.0,
        }

        def name_responder(url, _n):
            item = query(url)
            if item.get("q") == "同名 歌手":
                return {"lines": [], "trans": []}
            return {"lines": [[0, "只按歌名找到的歌词"]], "trans": []}

        with fake_runtime(module, name_responder) as calls:
            host._tick()
        params = [query(url) for url in calls]
        check(any(item.get("q") == "同名" for item in params),
              f"没有 ID 时没有退回只按歌名搜索：{params}")
        for item in params:
            check(item.get("queue_item_id") == "task-name",
                  f"普通歌名搜索丢了 queue_item_id：{item}")
        check(host._lyrics == [[0, "只按歌名找到的歌词"]],
              f"普通歌名搜索的歌词没有应用：{host._lyrics!r}")

        # 4) 迟到/过期回包：请求发出后切了任务，回包不能写歌词、封面或封面缓存。
        host = make_host(module)
        host._art_task = "task-old"
        host._cover_key = "task-old"
        host._lyric_song = "task-old"
        host._cover_task = "task-old"
        host._cover_source = old_pix
        host._lyrics = ["新任务歌词"]
        host._trans = []

        def stale_responder(_url, _n):
            # 模拟网络请求飞行期间切到了 task-new
            host._art_task = "task-new"
            host._cover_key = "task-new"
            host._lyric_song = "task-new"
            return {"queue_item_id": "task-old", "cover": cover_path,
                    "lines": [[0, "旧任务歌词"]], "trans": []}

        with fake_runtime(module, stale_responder):
            host._fetch_art("旧歌", "旧歌手", "999", "netease", "task-old")
        check(host._lyrics == ["新任务歌词"],
              f"迟到回包覆盖了新任务歌词：{host._lyrics!r}")
        check(host._cover_image is None,
              "迟到回包把旧任务封面写进了待贴图槽位")
        check("task-new" not in host._cover_cache,
              f"迟到回包按新任务键写入了封面缓存：{list(host._cover_cache)}")
        check(host._cover_task == "task-old",
              f"迟到回包抢走了当前封面任务键：{host._cover_task!r}")

        # 5) 切歌后取图失败要按原来的 10 秒节奏重试，即使界面上还留着旧封面。
        host = make_host(module)
        host._cover_source = old_pix
        host._cover_task = "old-task"
        host._lyric_song = "old-task"
        host._art_task = "old-task"
        host._cover_key = "old-task"
        host._cover_cache = {"old-task": old_pix}
        host._now = {
            "song": "新歌", "song_id": "222", "artist": "歌手",
            "platform": "netease", "media_id": "222", "queue_item_id": "task-new",
            "paused": False, "playing": True, "preparing": {}, "notice": {}, "offset": 0.0,
        }
        with fake_runtime(module, lambda _url, _n: {"lines": [], "trans": []}) as calls:
            host._tick()
            first = len(calls)
            host._cover_try = real_time.time() - 11
            host._tick()
            total = len(calls)
        check(first == 3, f"切歌后首次取图应重试 3 次，实际 {first} 次")
        check(total > first,
              f"有旧封面时切歌取图失败不再重试：{first} → {total} 次请求")
        for url in calls:
            item = query(url)
            check(item.get("queue_item_id") == "task-new",
                  f"切歌重试仍带旧任务键：{item}")

        # 6) 封面缓存本身也要认图片所属任务：旧任务图片不能缓存到新任务键下。
        host = make_host(module)
        host._cover_key = "task-new"
        host._cover_task = "old-task"
        host._cover_source = old_pix
        host._cover_cache = {}
        host._cover_image = QImage(cover_path)
        host._cover_image_task = "task-old"
        module.PlaybackMixin._apply_cover_now(host)
        check("task-new" not in host._cover_cache,
              f"旧任务封面被按新任务键缓存：{list(host._cover_cache)}")
        check(host._cover_source is old_pix,
              "旧任务封面覆盖了当前正在显示的封面")
        check(host._cover_task == "old-task",
              f"旧任务封面抢走了当前封面任务键：{host._cover_task!r}")

        # 7) 正常回包仍要能贴图并按任务键缓存，别为了防迟到把好回包也丢了。
        host = make_host(module)
        host._cover_key = "task-new"
        host._cover_task = ""
        host._cover_cache = {}
        host._cover_image = QImage(cover_path)
        host._cover_image_task = "task-new"
        module.PlaybackMixin._apply_cover_now(host)
        check(host._cover_cache.get("task-new") is not None,
              "当前任务封面没有被缓存")
        check(host._cover_task == "task-new",
              f"当前任务封面没有记录任务键：{host._cover_task!r}")
        check(host.cover.pixmap is not None, "当前任务封面没有贴到控件上")
        close_test_logs()

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("控制台媒体任务身份测试通过：快照字段、真实 media_id、任务隔离、迟到丢弃和失败重试")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
