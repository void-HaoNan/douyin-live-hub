"""M7 主题：三模式、未知键保留、外观切换、二级窗口令牌与热更新。

全部离屏运行，主题文件指向临时目录，不读写真实 data/theme.json。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QLabel, QWidget

import console_shell
import console_state as state
from console_dialogs import (
    CookieDialog,
    PlaylistDialog,
    SaveDialog,
    SongsDialog,
    ThemeDialog,
    UsageDialog,
)
from console_widgets import _PickRow
from lib import theme


def _rgb(value: str) -> tuple:
    text = str(value).strip()
    if text.startswith(("rgba", "rgb")):
        inside = text[text.index("(") + 1:text.rindex(")")]
        parts = [part.strip() for part in inside.split(",")]
        return tuple(round(float(part)) for part in parts[:3])
    text = text.lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    return tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))


def _lum(color: tuple) -> float:
    def channel(value: float) -> float:
        value = max(0.0, min(255.0, float(value))) / 255.0
        return value / 12.92 if value <= 0.03928 else ((value + 0.055) / 1.055) ** 2.4

    red, green, blue = (channel(part) for part in color)
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def contrast(foreground: str, background: str) -> float:
    first, second = _lum(_rgb(foreground)), _lum(_rgb(background))
    high, low = max(first, second), min(first, second)
    return (high + 0.05) / (low + 0.05)


def _write_theme(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False)


def _read_theme(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def _switch_theme_file(appearance: str) -> None:
    """只切主题文件：模拟外部主题变化/系统色广播触发的 restyle。"""
    theme.update({"appearance": appearance, "accent": "#39c5bb"})


def check_pick_row_theme(app: QApplication) -> list[str]:
    """_PickRow 的缩略图底与当前项文字必须跟 light→dark 换令牌。"""
    failures: list[str] = []
    _switch_theme_file("light")
    row = _PickRow("测试歌单", current=True)
    row.show()
    app.processEvents()
    try:
        light = console_shell.tokens()
        if light["popup_hover"] not in row.thumb.styleSheet():
            failures.append(
                f"_PickRow 缩略图没用 light popup_hover {light['popup_hover']}")
        if light["accent_text"] not in row.title.styleSheet():
            failures.append(
                f"_PickRow 当前项文字没用 light accent_text {light['accent_text']}")

        _switch_theme_file("dark")
        restyle = getattr(row, "restyle", None)
        if not callable(restyle):
            failures.append("_PickRow 没有主题刷新入口 restyle()")
        else:
            restyle()
            app.processEvents()
            dark = console_shell.tokens()
            if dark["popup_hover"] not in row.thumb.styleSheet():
                failures.append(
                    f"_PickRow 切 dark 后缩略图仍是旧色，应为 {dark['popup_hover']}")
            if dark["accent_text"] not in row.title.styleSheet():
                failures.append(
                    f"_PickRow 切 dark 后当前项文字仍是旧色，应为 {dark['accent_text']}")
            if light["popup_hover"] == dark["popup_hover"]:
                failures.append("测试前提不成立：light/dark popup_hover 相同")
    finally:
        row.close()
        row.deleteLater()
        app.processEvents()
    return failures


def check_playlist_row_theme(app: QApplication) -> list[str]:
    """PlaylistDialog 已打开时切主题，行内缩略图底与当前项文字必须重刷。"""
    failures: list[str] = []
    _switch_theme_file("light")
    dialog = PlaylistDialog(None, [
        {"id": "1", "name": "歌单一", "count": 2, "cover": ""},
    ], current_id="1")
    dialog.show()
    app.processEvents()
    try:
        row = dialog._rows[0]
        light = console_shell.tokens()
        if light["popup_hover"] not in row.thumb.styleSheet():
            failures.append("PlaylistDialog 行缩略图没用 light popup_hover")
        if light["accent_text"] not in row.title.styleSheet():
            failures.append("PlaylistDialog 当前项文字没用 light accent_text")

        _switch_theme_file("dark")
        dialog.restyle()
        app.processEvents()
        dark = console_shell.tokens()
        if dark["popup_hover"] not in row.thumb.styleSheet():
            failures.append(
                f"PlaylistDialog 切 dark 后缩略图仍是旧色，应为 {dark['popup_hover']}")
        if dark["accent_text"] not in row.title.styleSheet():
            failures.append(
                f"PlaylistDialog 切 dark 后当前项文字仍是旧色，应为 {dark['accent_text']}")
    finally:
        stop = getattr(dialog, "_thumb_stop", None)
        if stop is not None:
            stop.set()
        timer = getattr(dialog, "_thumb_timer", None)
        if timer is not None:
            timer.stop()
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
    return failures


def check_songs_placeholder_theme(app: QApplication) -> list[str]:
    """SongsDialog 切主题后要重建占位图，已加载封面的行不能被覆盖。"""
    failures: list[str] = []
    _switch_theme_file("light")
    state.apply(appearance="light", accent="#39c5bb")  # 初始占位图与 light 令牌对齐
    dialog = SongsDialog(None, "主题测试", [
        {"name": "已加载封面", "cover": ""},
        {"name": "仍是占位", "cover": ""},
    ])
    dialog.show()
    app.processEvents()
    try:
        items = [dialog.list.item(index) for index in range(dialog.list.count())]
        old_icon = dialog._ph_icon
        old_placeholder_key = items[1].icon().cacheKey()
        if old_icon is None or old_placeholder_key != old_icon.cacheKey():
            failures.append("测试前提不成立：占位行没有持有旧占位 icon")
        light = console_shell.tokens()
        light_pixel = tuple(
            items[1].icon().pixmap(40, 40).toImage().pixelColor(20, 10).getRgb()[:3])
        if light_pixel != _rgb(light["disabled_bg"]):
            failures.append(
                f"测试前提不成立：light 占位图像素 {light_pixel} 不是 "
                f"{_rgb(light['disabled_bg'])}")

        cover = QPixmap(40, 40)
        cover.fill(QColor("#ff0000"))
        items[0].setIcon(QIcon(cover))
        dialog._cover_cache[0] = cover
        cover_key = items[0].icon().cacheKey()
        dialog.list.setCurrentRow(1)

        _switch_theme_file("dark")
        dialog.restyle()
        app.processEvents()

        if dialog._ph_icon is old_icon:
            failures.append("SongsDialog 切主题后没有重新生成占位图")
        if items[1].icon().cacheKey() == old_placeholder_key:
            failures.append("SongsDialog 占位行仍在用旧 icon")
        dark = console_shell.tokens()
        dark_pixel = tuple(
            items[1].icon().pixmap(40, 40).toImage().pixelColor(20, 10).getRgb()[:3])
        if dark_pixel != _rgb(dark["disabled_bg"]):
            failures.append(
                f"SongsDialog 占位图没有取 dark 令牌：{dark_pixel} != "
                f"{_rgb(dark['disabled_bg'])}")
        if items[0].icon().cacheKey() != cover_key:
            failures.append("SongsDialog 用占位图覆盖了已加载的真实封面")
        if dialog.list.currentRow() != 1:
            failures.append("SongsDialog 切主题改掉了当前选中行")
    finally:
        timer = getattr(dialog, "_timer", None)
        if timer is not None:
            timer.stop()
        dialog.close()
        dialog.deleteLater()
        app.processEvents()
    return failures


_LIFECYCLE_CHILD = r'''
import importlib.util
import json
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = __ROOT__
sys.path.insert(0, ROOT)

from PySide6.QtCore import QEvent, QTimer
from PySide6.QtWidgets import QApplication, QDialog, QLabel, QWidget
from shiboken6 import Shiboken

app = QApplication([])
scenario = sys.argv[1]
with tempfile.TemporaryDirectory(prefix="dialog-lifecycle-") as tmp:
    import config
    import lib.crashlog
    import logger

    logger.LOG_DIR = os.path.join(tmp, "logs")
    logger.LOG_FILE = os.path.join(logger.LOG_DIR, "runtime.log")
    os.makedirs(logger.LOG_DIR, exist_ok=True)
    config.load = dict
    lib.crashlog.install = lambda *args, **kwargs: None

    import console_dialogs
    import console_mixins
    import console_settings
    import console_shell
    from lib import float_style, settings, theme

    settings.DATA_DIR = tmp
    settings.FILE = os.path.join(tmp, "settings.json")
    settings._LOCK_FILE = settings.FILE + ".lock"
    settings._cache["mtime"] = None
    settings._cache["data"] = {}
    theme.FILE = os.path.join(tmp, "theme.json")
    theme.TOKENS_FILE = os.path.join(tmp, "theme_tokens.json")
    float_style.FILE = os.path.join(tmp, "float_style.json")
    theme.invalidate()
    with open(theme.FILE, "w", encoding="utf-8") as handle:
        json.dump({"appearance": "light", "accent": "#39c5bb"}, handle)

    host = QWidget()
    host.show()
    app.processEvents()
    host.apply_theme = lambda data: None
    host._follow_cover = False
    host._run_bg = lambda fn, done=None: None
    host._asr_service_choices = lambda *args, **kwargs: []
    host._desktop_service_choices = lambda *args, **kwargs: []
    host._settings_dialog = None
    host._settings_qss = lambda: ""
    host._set_status = lambda *args, **kwargs: None
    host.refresh_usage_now = lambda: None
    host.adjust_balance = lambda *args, **kwargs: None
    host.status = QLabel("")
    host._set_player_float = lambda *args, **kwargs: None
    host._player_float_alive = lambda: False
    host._set_chat_float = lambda *args, **kwargs: None
    host._chat_float_open = lambda *args, **kwargs: False
    host._sync_panel_controls = lambda: None
    host._sync_frequency_lock = lambda: None

    captured = []

    def record(cls):
        def make(*args, **kwargs):
            dialog = cls(*args, **kwargs)
            captured.append(dialog)
            return dialog

        return make

    def load_console():
        path = os.path.join(ROOT, "控制台.py")
        spec = importlib.util.spec_from_file_location("lifecycle_console", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules["lifecycle_console"] = module
        spec.loader.exec_module(module)
        return module

    def close_all():
        for widget in app.topLevelWidgets():
            if not isinstance(widget, QDialog) or not widget.isVisible():
                continue
            if scenario in ("pick_items", "save", "settings_accept"):
                widget.accept()
            elif scenario == "settings_secondary":
                widget._open_secondary(lambda: None)
            else:
                widget.reject()

    QTimer.singleShot(80, close_all)
    if scenario == "theme":
        module = load_console()
        module.ThemeDialog = record(console_dialogs.ThemeDialog)
        module.ACCENT = "#39c5bb"
        module.CARD_ALPHA = 255
        module.CHAT_FONT = 18.0
        module.COVER_MODE = "square"
        module.APPEARANCE = "light"
        module.Console.open_theme_dialog(host)
    elif scenario == "settings":
        module = load_console()
        console_settings.SettingsDialog = record(console_settings.SettingsDialog)
        module.Console.open_settings_dialog(host)
    elif scenario == "usage":
        console_dialogs.UsageDialog = record(console_dialogs.UsageDialog)
        console_mixins.get_json = lambda *args, **kwargs: {}
        host._run_bg = lambda fn, done=None: done(fn(), None)
        console_mixins.SettingsMixin.open_usage_dialog(host)
    elif scenario == "cookie":
        console_mixins.CookieDialog = record(console_dialogs.CookieDialog)
        console_mixins.PlatformMixin.ask_cookie(host)
    elif scenario == "confirm":
        console_shell.ThemeAwareDialog = record(console_shell.ThemeAwareDialog)
        console_shell.confirm_dialog(host, "测试", "内容")
    elif scenario == "playlist":
        console_mixins.PlaylistDialog = record(console_dialogs.PlaylistDialog)
        console_mixins.PlaybackMixin._show_playlist_dialog(
            host, [{"id": "p1", "name": "歌单", "count": 3, "cover": ""}], "p1")
    elif scenario == "pick_items":
        module = load_console()
        picked = module.Console._pick_items(
            host, "选择", [("A", "a"), ("B", "b")])
    elif scenario == "save":
        module = load_console()

        class FakeToggle:
            def __init__(self, value):
                self.value = value

            def isChecked(self):
                return self.value

        class FakeLabel:
            def __init__(self, value):
                self.value = value

            def text(self):
                return self.value

        host.require_gift = FakeToggle(True)
        host.moderator_free = FakeToggle(True)
        host.gift_voice = FakeToggle(True)
        host.cost_label = FakeLabel("37")
        host.reply_voice = FakeToggle(True)
        host.mic_enabled = FakeToggle(True)
        host.ambient_toggle = FakeToggle(True)
        host.status = FakeLabel("背景歌单：测试")
        host._set_status = lambda *args, **kwargs: None
        host._mode = "random"
        module.SaveDialog = record(console_dialogs.SaveDialog)
        module.save_reply_voice = lambda on: None
        module.save_mic_enabled = lambda on: None
        module.post_json = lambda *args, **kwargs: {"ok": True}
        module.Console.save(host)
    elif scenario in ("settings_accept", "settings_reject", "settings_secondary"):
        callbacks = []
        host._run_bg = lambda fn, done=None: callbacks.append(done)
        module = load_console()
        module.Console.open_settings_dialog(host)
    else:
        raise SystemExit(2)

    app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    app.processEvents()
    if scenario.startswith("settings_"):
        errors = []
        for callback in list(callbacks):
            if callback is None:
                continue
            try:
                callback({}, None)
            except Exception as error:  # noqa: BLE001
                errors.append(f"{type(error).__name__}: {error}")
        payload = {"callbacks": len(callbacks), "errors": len(errors)}
    else:
        if scenario == "pick_items":
            captured = host.findChildren(QDialog)
        payload = {
            "count": len(captured),
            "alive": [bool(Shiboken.isValid(dialog)) for dialog in captured],
        }
        if scenario == "pick_items":
            payload["selected"] = picked
    print(json.dumps(payload), flush=True)
    # 关闭文件日志，否则 Windows 会锁住临时目录，TemporaryDirectory 清理失败。
    import logging
    for name in list(logging.Logger.manager.loggerDict):
        logger_obj = logging.getLogger(name)
        for handler in list(logger_obj.handlers):
            try:
                handler.close()
                logger_obj.removeHandler(handler)
            except Exception:  # noqa: BLE001
                pass
    sys.exit(0)
'''


_EXIT_LIFECYCLE_CHILD = r'''
import importlib.util
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = __ROOT__
sys.path.insert(0, ROOT)
tmp = tempfile.mkdtemp(prefix="main-exit-lifecycle-")
os.makedirs(os.path.join(tmp, "data"), exist_ok=True)

import lib.apppaths as apppaths

apppaths.app_dir = lambda: tmp

import config

config.load = lambda: {}

import lib.crashlog

lib.crashlog.install = lambda *args, **kwargs: None

import PySide6.QtCore as QtCore
from PySide6.QtCore import QEvent, QTimer, qInstallMessageHandler
from PySide6.QtWidgets import QApplication, QComboBox, QWidget

WARNING_FILE = os.environ["M8_EXIT_WARNING_FILE"]
_handlers = []
_real_qinstall = qInstallMessageHandler


def _record(mode, context, message):
    with open(WARNING_FILE, "a", encoding="utf-8") as handle:
        handle.write(f"{threading.current_thread().name}\t{message}\n")
        handle.flush()


def _patched_qinstall(handler):
    def wrapped(mode, context, message):
        _record(mode, context, message)
    _handlers.append(wrapped)
    return _real_qinstall(wrapped)


QtCore.qInstallMessageHandler = _patched_qinstall

spec = importlib.util.spec_from_file_location("exit_lifecycle_console",
                                              os.path.join(ROOT, "控制台.py"))
module = importlib.util.module_from_spec(spec)
sys.modules["exit_lifecycle_console"] = module
spec.loader.exec_module(module)

import console_helpers
import console_layout
import console_mixins
import console_settings


def _null(*args, **kwargs):
    return {}


for mod in (module, console_helpers, console_layout, console_mixins, console_settings):
    for name in ("get_json", "post", "post_json"):
        if hasattr(mod, name):
            setattr(mod, name, _null)
    if hasattr(mod, "service_running"):
        mod.service_running = lambda *args, **kwargs: False

module.log = type("NullLog", (), {
    "info": lambda *args, **kwargs: None,
    "warning": lambda *args, **kwargs: None,
    "error": lambda *args, **kwargs: None,
    "debug": lambda *args, **kwargs: None,
})()
module._single_instance = lambda: True
module._prime_model_choices = lambda: None


class FakeConsole(QWidget):
    """只保留退出生命周期相关对象：主窗口、定时器和一个 QComboBox。"""

    def __init__(self):
        super().__init__()
        self.setObjectName("fakeConsole")
        self.timer = QTimer(self)
        self.timer.start(1000)
        self.combo = QComboBox(self)
        self.combo.addItems(["A", "B"])
        QTimer.singleShot(2500, QApplication.instance().quit)

    def ensure_services_started(self):
        pass

    def after_services_ready(self):
        pass

    def refresh_setup_state(self):
        pass

    def maybe_show_first_run_wizard(self):
        pass


module.Console = FakeConsole
code = module.main()
print(f"MAIN_RETURN {code}", flush=True)
# 生产退出用非 daemon 的 threading.Timer 调 os._exit；这里保留同一时序。
threading.Timer(0.6, lambda: os._exit(0)).start()
time.sleep(1.2)
'''


def check_main_exit_teardown() -> list[str]:
    """main() 返回后必须把 QApplication 收在主线程。

    独立子进程里只放一个真 QComboBox（Qt 会为它建 C++ 弹层对象，带内部定时器）：
    如果 main() 把 QApplication 留给进程退出线程，Qt 会在那个线程析构这些对象，
    报 QObject::killTimer / ~QObject 跨线程警告。子进程按生产时序用
    threading.Timer + os._exit 退出，父进程只检查退出期告警。
    """
    failures: list[str] = []
    script = _EXIT_LIFECYCLE_CHILD.replace("__ROOT__", repr(ROOT))
    with tempfile.TemporaryDirectory(prefix="main-exit-test-") as tmp:
        child = os.path.join(tmp, "exit_lifecycle_child.py")
        warning_file = os.path.join(tmp, "warnings.txt")
        with open(child, "w", encoding="utf-8") as handle:
            handle.write(script)
        env = dict(os.environ)
        env["QT_QPA_PLATFORM"] = "offscreen"
        env["M8_EXIT_WARNING_FILE"] = warning_file
        try:
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", child],
                cwd=ROOT, env=env, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=30, check=False)
        except Exception as error:  # noqa: BLE001
            return [f"main 退出生命周期子进程失败：{error}"]
        lines = []
        if os.path.isfile(warning_file):
            with open(warning_file, encoding="utf-8", errors="replace") as handle:
                lines = [line.strip() for line in handle if line.strip()]
        bad = [line for line in lines
               if "QObject::killTimer" in line
               or "Timers cannot be stopped from another thread" in line]
        if proc.returncode != 0:
            failures.append(
                f"main 退出生命周期子进程退出码 {proc.returncode}："
                f"{(proc.stderr or proc.stdout or '')[-300:]}")
        elif "MAIN_RETURN" not in (proc.stdout or ""):
            failures.append(f"main 退出生命周期子进程没有跑到 main() 返回：{proc.stdout!r}")
        if bad:
            failures.append(f"main() 退出后仍有跨线程定时器告警：{bad[:3]}")
    return failures


def check_public_dialog_lifecycles() -> list[str]:
    """公共入口返回后，对话框必须已在 GUI 线程进入删除队列。

    每个入口在独立子进程里跑真实 Qt 事件循环：调用入口、定时关闭、处理
    DeferredDelete，然后检查 C++ 对象是否仍有效。没有 deleteLater 的入口
    会把带 QTimer 的窗口留给 GC，后台线程最后释放时就会跨线程析构。
    """
    failures: list[str] = []
    script = _LIFECYCLE_CHILD.replace("__ROOT__", repr(ROOT))
    with tempfile.NamedTemporaryFile("w", suffix=".py", delete=False,
                                     encoding="utf-8") as handle:
        handle.write(script)
        child = handle.name
    env = dict(os.environ)
    env["QT_QPA_PLATFORM"] = "offscreen"
    try:
        for scenario in ("theme", "settings", "usage", "cookie", "confirm", "playlist",
                         "pick_items", "save",
                         "settings_accept", "settings_reject", "settings_secondary"):
            try:
                proc = subprocess.run(
                    [sys.executable, "-X", "utf8", child, scenario],
                    cwd=ROOT, env=env, capture_output=True, text=True,
                    encoding="utf-8", errors="replace", timeout=30, check=False)
            except Exception as error:  # noqa: BLE001
                failures.append(f"{scenario} 生命周期子进程失败：{error}")
                continue
            if proc.returncode != 0:
                failures.append(
                    f"{scenario} 生命周期子进程退出码 {proc.returncode}："
                    f"{(proc.stderr or proc.stdout or '')[-300:]}")
                continue
            lines = [line for line in (proc.stdout or "").splitlines() if line.strip()]
            try:
                payload = json.loads(lines[-1])
            except (IndexError, ValueError):
                failures.append(f"{scenario} 生命周期子进程没有结果：{proc.stdout!r}")
                continue
            if scenario.startswith("settings_"):
                if int(payload.get("callbacks") or 0) < 1:
                    failures.append(f"{scenario} 没有捕获到后台回调")
                if int(payload.get("errors") or 0):
                    failures.append(
                        f"{scenario} 关闭后回调访问了已删除控件：{payload.get('errors')} 次")
                continue
            if scenario == "pick_items":
                if payload.get("selected") != ["a", "b"]:
                    failures.append(f"pick_items 返回值丢了选中项：{payload.get('selected')}")
                if any(bool(item) for item in payload.get("alive") or []):
                    failures.append(
                        f"pick_items 返回后对话框仍未销毁：{payload.get('alive')}")
                continue
            if int(payload.get("count") or 0) < 1:
                failures.append(f"{scenario} 入口没有创建对话框")
                continue
            if any(bool(item) for item in payload.get("alive") or []):
                failures.append(
                    f"{scenario} 入口返回后对话框仍未销毁：{payload.get('alive')}")
    finally:
        try:
            os.unlink(child)
        except OSError:
            pass
    return failures


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        theme_file = os.path.join(tmp, "theme.json")
        theme.FILE = theme_file
        state.THEME_FILE = theme_file
        _write_theme(theme_file, {
            "accent": "#39c5bb",
            "appearance": "dark",
            "accent_palette": {"seed": 1},
            "personal_note": "别丢",
        })

        # 1) 主题文件唯一入口：load/save/apply 都保留 appearance 和未知键
        loaded = state.load_theme()
        if loaded.get("appearance") != "dark":
            failures.append(f"load_theme 丢了 appearance：{loaded}")
        if loaded.get("personal_note") != "别丢" or loaded.get("accent_palette") != {"seed": 1}:
            failures.append(f"load_theme 丢了未知键：{loaded}")
        state.save_theme({"accent": "#ff0000"})
        saved = _read_theme(theme_file)
        if saved.get("accent") != "#ff0000":
            failures.append(f"save_theme 没写入新强调色：{saved}")
        if saved.get("appearance") != "dark" or saved.get("personal_note") != "别丢":
            failures.append(f"save_theme 覆盖掉了 appearance/未知键：{saved}")
        theme.update({"chat_font": 20})
        saved = _read_theme(theme_file)
        if saved.get("chat_font") != 20 or saved.get("personal_note") != "别丢":
            failures.append(f"theme.update 没合并未知键：{saved}")
        state.THEME = dict(loaded)
        state.apply(appearance="light", accent="#123456", custom_runtime="keep")
        if state.APPEARANCE != "light" or state.ACCENT != "#123456":
            failures.append(
                f"state.apply 没更新运行态外观/强调色：{state.APPEARANCE}/{state.ACCENT}")
        if state.THEME.get("custom_runtime") != "keep":
            failures.append(f"state.apply 丢了传入的新键：{state.THEME}")
        if state.THEME.get("personal_note") != "别丢":
            failures.append(f"state.apply 丢了主题里的未知键：{state.THEME}")

        # 2) 三种外观：system 解析成 light/dark，亮暗语义令牌都可读
        if theme.resolve("light") != "light" or theme.resolve("dark") != "dark":
            failures.append("theme.resolve 没有原样返回 light/dark")
        if theme.resolve("system") not in ("light", "dark"):
            failures.append(f"system 没有解析成实际模式：{theme.resolve('system')}")
        with mock.patch("lib.theme.read_system_dark", return_value=True):
            if theme.resolve("system") != "dark":
                failures.append("跟随系统在系统深色时没有解析成 dark")
            if theme.palette(theme.resolve("system"), "#39c5bb")["mode"] != "dark":
                failures.append("跟随系统的语义令牌没有使用深色模式")
        with mock.patch("lib.theme.read_system_dark", return_value=False):
            if theme.resolve("system") != "light":
                failures.append("跟随系统在系统浅色时没有解析成 light")
        required = ("window", "card", "text", "muted", "border", "button", "input",
                    "popup", "disabled", "shadow", "float", "bubble",
                    "accent_soft", "danger", "warning")
        for mode in ("light", "dark"):
            palette = theme.palette(mode, "#39c5bb")
            missing = [key for key in required if key not in palette]
            if missing:
                failures.append(f"{mode} 缺少语义令牌：{missing}")
                continue
            if contrast(palette["text"], palette["window"]) < 4.5:
                failures.append(f"{mode} 正文对比度不足：{palette['text']} / {palette['window']}")
            if contrast(palette["muted"], palette["window"]) < 3.0:
                failures.append(f"{mode} 次要文字对比度不足：{palette['muted']}")
            if contrast(palette["disabled"], palette["window"]) < 2.5:
                failures.append(f"{mode} 禁用文字对比度不足：{palette['disabled']}")
            if contrast(palette["danger"], palette["window"]) < 3.0:
                failures.append(f"{mode} 危险色不可读：{palette['danger']}")
            if contrast(palette["warning"], palette["window"]) < 3.0:
                failures.append(f"{mode} 警告色不可读：{palette['warning']}")
        for accent in ("#39c5bb", "#4a90e2", "#f7d06b", "#2ecc71"):
            on_color = theme.accent_on(accent)
            if contrast(on_color, accent) < 4.5:
                failures.append(f"accent_on 在 {accent} 上不可读：{on_color}")
            for mode in ("light", "dark"):
                text_color = theme.accent_text(accent, mode)
                background = theme.palette(mode, accent)["window"]
                if contrast(text_color, background) < 3.0:
                    failures.append(
                        f"{mode} 的 accent_text 不可读：{accent} -> {text_color}")

        # 3) signature 涵盖模式 / 字体 / 背景
        theme.update({"appearance": "light", "chat_font": 18, "bg_image": ""})
        base = theme.signature()
        for patch in ({"appearance": "dark"}, {"chat_font": 21},
                      {"bg_image": os.path.join(tmp, "bg.png")}):
            theme.update(patch)
            if theme.signature() == base:
                failures.append(f"signature 没有反映变化：{patch}")
            theme.update({"appearance": "light", "chat_font": 18, "bg_image": ""})

        # 4) 主题窗口：三组、三模式、旧构造签名、result 带 appearance
        host = QWidget()
        legacy = ThemeDialog(host, "#39c5bb", 220, 18, "vinyl", "ghost", True)
        labels = [label.text() for label in legacy.findChildren(QLabel)]
        for title in ("外观模式", "强调色与字体", "悬浮窗与封面"):
            if title not in labels:
                failures.append(f"主题窗口缺少分组 {title!r}：{labels}")
        for text in ("卡片透明度", "卡片不透明度", "对话字号"):
            if not any(text in label for label in labels):
                failures.append(f"主题窗口暗色文案缺少 {text!r}")
        for text in ("白底透明度", "白底不透明", "记事本字号"):
            if any(text in label for label in labels):
                failures.append(f"主题窗口仍在用旧文案 {text!r}")
        modes = [legacy.appearance.itemData(index)
                 for index in range(legacy.appearance.count())]
        for mode in ("light", "dark", "system"):
            if mode not in modes:
                failures.append(f"外观模式缺少 {mode!r}：{modes}")
        legacy.appearance.setCurrentIndex(legacy.appearance.findData("dark"))
        legacy._accept()
        result = legacy.result or {}
        for key in ("accent", "card_alpha", "chat_font", "bg_image", "cover_mode",
                    "float_bg", "float_opacity", "follow_cover", "appearance"):
            if key not in result:
                failures.append(f"主题 result 缺少 {key!r}：{result}")
        if result.get("appearance") != "dark":
            failures.append(f"主题 result 没有保存外观模式：{result}")
        if result.get("cover_mode") != "vinyl" or result.get("float_bg") != "ghost":
            failures.append(f"旧构造参数没有保留：{result}")
        keyword = ThemeDialog(host, accent="#39c5bb", alpha=200, chat_font=18,
                              cover_mode="square", appearance="dark")
        if keyword.appearance.currentData() != "dark":
            failures.append("关键字构造没有应用 appearance")

        # 5) ThemeAwareDialog：热更新只重刷样式，不关闭窗口
        theme.update({"appearance": "light", "accent": "#39c5bb"})
        dialog = console_shell.ThemeAwareDialog(host, title="测试")
        dialog.show()
        app.processEvents()
        light_qss = dialog.styleSheet()
        theme.update({"appearance": "dark"})
        dialog.restyle()
        dark_qss = dialog.styleSheet()
        if light_qss == dark_qss:
            failures.append("主题外壳在暗色下没有重刷样式")
        for needle in ("QScrollBar::handle", "QPushButton:disabled",
                       "QListWidget::item:selected", "QComboBox:disabled"):
            if needle not in dark_qss:
                failures.append(f"二级窗口样式缺少 {needle!r}")
        if not dialog.isVisible() or dialog.result() != 0:
            failures.append("主题热更新把二级窗口关掉了")
        # 主题文件在别处变化时，基类自己轮询重刷（不需要重建/关闭窗口）
        theme.update({"appearance": "light"})
        dialog.restyle()
        theme.update({"appearance": "dark"})
        deadline = time.perf_counter() + 2.5
        while time.perf_counter() < deadline and dialog.styleSheet() == light_qss:
            app.processEvents()
            time.sleep(0.02)
        if dialog.styleSheet() == light_qss:
            failures.append("主题文件变化后二级窗口没有自动重刷")
        if not dialog.isVisible():
            failures.append("自动重刷把二级窗口关掉了")
        dark_cards = [line for line in dark_qss.split("}")
                         if "QFrame#card" in line and "#ffffff" in line]
        if dark_cards:
            failures.append(f"暗色卡片仍是硬编码白底：{dark_cards[:1]}")

        # 6) 二级窗口不再硬编码白卡；主题/保存窗口跟随暗色令牌
        for cls in (ThemeDialog, SaveDialog, SongsDialog, PlaylistDialog,
                    CookieDialog, UsageDialog):
            if not issubclass(cls, console_shell.ThemeAwareDialog):
                failures.append(f"{cls.__name__} 没有使用共享 ThemeAwareDialog")
        if "ThemeAwareDialog" not in console_shell.confirm_dialog.__code__.co_names:
            failures.append("确认框没有使用共享 ThemeAwareDialog")
        for name, window in (("主题", ThemeDialog(host, "#39c5bb", 255, 18, "square")),
                             ("保存", SaveDialog(host, True, [("主题", "已保存")]))):
            window.show()
            app.processEvents()
            window.restyle()
            qss = window.styleSheet()
            if "QFrame#card{background:#ffffff" in qss.replace(" ", ""):
                failures.append(f"{name}窗口暗色下仍是硬编码白卡")
            window.deleteLater()
            app.processEvents()
        if theme.palette("dark")["card"].lower() in ("#ffffff", "#fff"):
            failures.append("暗色卡片令牌仍是白色")

        # 7) 二维码白底不能跟着暗色变黑
        from console_dialogs import qr_backdrop
        if qr_backdrop() != "#ffffff":
            failures.append(f"二维码底色不是白色：{qr_backdrop()}")

        # 8) 已打开的列表行/歌曲占位图必须随主题重刷，不能缓存旧色
        failures.extend(check_pick_row_theme(app))
        failures.extend(check_playlist_row_theme(app))
        failures.extend(check_songs_placeholder_theme(app))
        failures.extend(check_public_dialog_lifecycles())
        failures.extend(check_main_exit_teardown())
    if failures:
        for item in dict.fromkeys(failures):
            print("  [失败]", item)
        return 1
    print("主题窗口测试通过：三模式 / 未知键 / 外观切换 / 二级窗口令牌 / 热更新")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
