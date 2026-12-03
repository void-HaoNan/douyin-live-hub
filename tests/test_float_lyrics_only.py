"""「只显示歌词」设置：注册表、设置目录入口、悬浮窗布局切换都要对得上。

2026-11-20 用户要求：设置里加一个开关，让播放器悬浮窗只显示歌词。
这里验证三件事：
  1. 键在 SCHEMA 里注册（bool，默认关）；
  2. 在设置目录「系统与界面 → 启动与界面」里能看到（否则等于假开关）；
  3. 打开后窗口收成歌词条、最小尺寸变小；关掉能还原；离屏渲染一次不抛错。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import player_float
from lib import settings, settings_catalog

KEY = "ui.float_lyrics_only"


def check_registry() -> list[str]:
    failures: list[str] = []
    spec = settings.SCHEMA.get(KEY)
    if spec is None:
        failures.append(f"{KEY} 没有注册进 settings.SCHEMA")
    else:
        if spec.get("type") is not bool:
            failures.append(f"{KEY} 类型应为 bool，实际 {spec.get('type')}")
        if spec.get("default") is not False:
            failures.append(f"{KEY} 默认值应为 False（不改变现有行为），实际 {spec.get('default')}")
        if str(spec.get("apply") or "") != "hot":
            failures.append(f"{KEY} 应热生效（apply=hot），实际 {spec.get('apply')}")
    if KEY not in settings_catalog.visible_keys():
        failures.append(f"{KEY} 不在设置目录里，界面上看不到")
    return failures


def check_layout() -> list[str]:
    failures: list[str] = []
    app = QApplication.instance() or QApplication([])
    stubs = ("_restore_geometry", "_mark_alive", "_save_geometry", "refresh", "_poll_loop")
    saved = {name: getattr(player_float.PlayerFloat, name) for name in stubs}
    saved_enabled = player_float.lyrics_only_enabled
    window = None
    try:
        for name in stubs:
            setattr(player_float.PlayerFloat, name, lambda self, *a, **k: None)
        player_float.lyrics_only_enabled = lambda: True
        window = player_float.PlayerFloat()

        if not window._lyrics_only:
            failures.append("打开设置后窗口没有进入只显示歌词模式")
        if window.height() != player_float.LYRICS_ONLY_H:
            failures.append(f"歌词条高度应为 {player_float.LYRICS_ONLY_H}，实际 {window.height()}")
        if window.minimumHeight() != player_float.LYRICS_ONLY_MIN_H:
            failures.append(f"歌词条最小高度应为 {player_float.LYRICS_ONLY_MIN_H}，"
                            f"实际 {window.minimumHeight()}")

        # 真正走一遍 paintEvent：只画歌词的分支要是抛异常，这里会直接炸出来
        try:
            image = window.grab()
        except Exception as error:  # noqa: BLE001 - 渲染失败要报出来
            failures.append(f"只显示歌词模式渲染失败：{type(error).__name__}: {error}")
        else:
            if image.isNull() or image.width() < 10:
                failures.append("只显示歌词模式渲染出的是空图")

        player_float.lyrics_only_enabled = lambda: False
        window._apply_lyrics_mode()
        if window._lyrics_only:
            failures.append("关掉设置后仍停在只显示歌词模式")
        if window.minimumHeight() != 520:
            failures.append(f"关掉后最小高度应还原成 520，实际 {window.minimumHeight()}")
        if window.height() <= player_float.LYRICS_ONLY_H:
            failures.append(f"关掉后窗口高度没有还原：{window.height()}")
    except Exception as error:  # noqa: BLE001 - 测试要报出是哪一步崩了
        failures.append(f"布局切换检查抛异常：{type(error).__name__}: {error}")
    finally:
        for name, value in saved.items():
            setattr(player_float.PlayerFloat, name, value)
        player_float.lyrics_only_enabled = saved_enabled
        if window is not None:
            window.deleteLater()
        app.processEvents()
    return failures


def check_startup_keeps_size() -> list[str]:
    """启动时就是「完整悬浮窗」时，不能被模式初始化改回默认尺寸。

    2026-11-20 实测过一次：_apply_lyrics_mode(force=True) 无条件按基准尺寸
    resize，把 _restore_geometry 刚恢复的 341×521 覆盖成 420×680，
    用户拖好的窗口重启就变大。
    """
    failures: list[str] = []
    app = QApplication.instance() or QApplication([])
    stubs = ("_mark_alive", "_save_geometry", "refresh", "_poll_loop")
    saved = {name: getattr(player_float.PlayerFloat, name) for name in stubs}
    saved_restore = player_float.PlayerFloat._restore_geometry
    saved_enabled = player_float.lyrics_only_enabled
    window = None
    try:
        for name in stubs:
            setattr(player_float.PlayerFloat, name, lambda self, *a, **k: None)

        def fake_restore(self):
            self._want_size = player_float.QSize(341, 521)
            self.resize(341, 521)

        player_float.PlayerFloat._restore_geometry = fake_restore
        player_float.lyrics_only_enabled = lambda: False
        window = player_float.PlayerFloat()
        if (window.width(), window.height()) != (341, 521):
            failures.append("启动时普通模式把恢复的窗口尺寸改掉了："
                            f"{window.width()}x{window.height()}，期望 341x521")
    except Exception as error:  # noqa: BLE001 - 测试要报出是哪一步崩了
        failures.append(f"启动尺寸检查抛异常：{type(error).__name__}: {error}")
    finally:
        player_float.PlayerFloat._restore_geometry = saved_restore
        for name, value in saved.items():
            setattr(player_float.PlayerFloat, name, value)
        player_float.lyrics_only_enabled = saved_enabled
        if window is not None:
            window.deleteLater()
        app.processEvents()
    return failures


def main() -> int:
    failures = check_registry()
    failures.extend(check_layout())
    failures.extend(check_startup_keeps_size())
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("只显示歌词：设置项已注册、有界面入口、开关能收成歌词条并还原")
    return 0


if __name__ == "__main__":
    sys.exit(main())
