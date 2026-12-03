"""全部数值设置及主面板唱歌费用：真实离屏控件的范围、步长和保存测试。"""
from __future__ import annotations

import importlib.util
import io
import os
import re
import sys
import tempfile
import urllib.request
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QLineEdit

import console_mixins
import console_settings
import console_state
from console_settings import Stepper
from console_shell import VectorButton
from lib import float_style, settings

UNIT_IN_LABEL = re.compile(r"[（(]\s*(?:秒|毫秒|条|分钟|MB|字|倍|最小礼物单位)\s*[）)]")
KNOWN_UNITS = {"秒", "毫秒", "条", "分钟", "MB", "字", "倍", "最小礼物单位"}
EXPECTED_UNITS = {
    "screen.interval": "秒",
    "screen.commentary_interval": "秒",
    "song.cost": "最小礼物单位",
    "voice.direct_context": "条",
    "live.context_minutes": "分钟",
    "voice.mic_silence": "秒",
    "voice.mic_merge": "秒",
    "voice.mic_vad_threshold": "",
    "voice.mic_vad_min_speech": "秒",
    "voice.cache_limit_mb": "MB",
    "voice.gain": "倍",
    "chat.min_gap": "秒",
    "danmaku.reply_per_minute": "条",
    "mic.reply_per_minute": "条",
    "mic.reply_cooldown": "秒",
    "mic.reply_cap": "条",
    "desktop.stt_vad_silence": "毫秒",
    "desktop.stt_max_speak": "毫秒",
    "desktop.stt_end_window": "毫秒",
    "mic.burst_silence": "秒",
    "mic.max_span": "秒",
    "live.danmaku_count": "条",
    "live.danmaku_chars": "字",
    "live.screen_chars": "字",
    "live.total_chars": "字",
}


def load_console():
    path = os.path.join(ROOT, "控制台.py")
    spec = importlib.util.spec_from_file_location("console_stepper_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def check_console_cost(app) -> list[str]:
    failures = []
    console_mixins.post = lambda *args, **kwargs: {"ok": True}
    console_mixins.post_json = lambda *args, **kwargs: {"ok": True}
    console_mixins.get_json = lambda *args, **kwargs: {}
    console_mixins.log_action = lambda *args, **kwargs: None
    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = lambda *args, **kwargs: io.BytesIO(b'{"volume": 0.4}')
    try:
        module = load_console()
        module.get_json = lambda *args, **kwargs: {}
        module.service_running = lambda *args, **kwargs: False
        with mock.patch.object(module.Console, "_restore_floats", lambda self: None):
            window = module.Console()
        if hasattr(window, "timer"):
            window.timer.stop()
        for name in ("_float_watch", "_theme_watch"):
            watch = getattr(window, name, None)
            if watch is not None:
                watch.stop()
        window.show()
        app.processEvents()
        cost_name = window.live_cost_name
        if cost_name.width() < cost_name.sizeHint().width():
            failures.append(
                f"唱歌费用完整文案被压缩：可用 {cost_name.width()}，需要 {cost_name.sizeHint().width()}")
        cost_stepper = getattr(window, "live_cost_stepper", None)
        if not isinstance(cost_stepper, console_settings.Stepper):
            failures.append("主面板唱歌费用没有复用统一 Stepper")
        else:
            if window.cost_label is not cost_stepper.value_edit:
                failures.append("主面板唱歌费用仍不是可直接编辑的数值框")
            unit_label = getattr(cost_stepper, "unit_label", None)
            if unit_label is None or unit_label.text() != "最小礼物单位":
                failures.append("主面板唱歌费用右侧没有单位")
            else:
                needed = unit_label.fontMetrics().horizontalAdvance(unit_label.text())
                if unit_label.width() < needed:
                    failures.append(
                        f"唱歌费用单位被截：{unit_label.width()} < {needed}（{unit_label.text()}）")
                if cost_stepper.value_edit.width() < 82:
                    failures.append(
                        f"唱歌费用数值框被压到 {cost_stepper.value_edit.width()} < 82")
                if unit_label.y() != cost_stepper.value_edit.y():
                    failures.append("主面板唱歌费用单位没有垂直居中")
                if not (cost_stepper.value_edit.geometry().right() < cost_stepper.plus.x()
                        < unit_label.x()):
                    failures.append("主面板唱歌费用 x 顺序必须是 数值 < 加 < 单位")
            from PySide6.QtCore import QPoint
            card = getattr(window, "live_card", None)
            if card is not None:
                right = cost_stepper.mapTo(card, QPoint(cost_stepper.width(), 0)).x()
                if right > card.contentsRect().right():
                    failures.append(
                        f"主面板唱歌费用超出卡片：{right} > {card.contentsRect().right()}")
            if cost_name.text() != "唱歌费用":
                failures.append(f"主面板唱歌费用名称仍带括号单位：{cost_name.text()!r}")
            cost_stepper.value_edit.setText("45")
            cost_stepper.value_edit.editingFinished.emit()
            if settings.get("song.cost") != 45:
                failures.append(f"主面板直接编辑没有保存：{settings.get('song.cost')}")
            cost_stepper.value_edit.setText("不是数字")
            cost_stepper.value_edit.editingFinished.emit()
            if "请输入" not in window.status.text():
                failures.append(f"主面板非法输入没有提示：{window.status.text()!r}")
            settings.set("song.cost", 20)
            cost_stepper.set_value(20)
            cost_stepper.value_edit.setText("5000")
            cost_stepper.value_edit.editingFinished.emit()
            if settings.get("song.cost") != 20:
                failures.append("主面板越界先写入了生效值")
            if "范围" not in window.status.text():
                failures.append(f"主面板越界没有提示：{window.status.text()!r}")
        settings.set("song.cost", 1)
        window._change_live_cost(-1)
        if settings.get("song.cost") != 1 or window.cost_label.text() != "1":
            failures.append(f"唱歌费用下限不是 1：{settings.get('song.cost')}")
        settings.set("song.cost", 1000)
        window._change_live_cost(1)
        if settings.get("song.cost") != 1000 or window.cost_label.text() != "1000":
            failures.append(f"唱歌费用上限不是 1000：{settings.get('song.cost')}")

        settings.set("song.cost", 37)
        window.cost_label.setText("37")
        window._on_require_gift(False)
        if settings.get("song.cost") != 37 or window.cost_label.text() != "37":
            failures.append("关闭唱歌礼物不应清空唱歌费用")
        expected_labels = {
            "cost": "唱歌费用",
            "mod": "房管唱歌免费",
        }
        for labels in module.LIVE_PLATFORM_LABELS.values():
            if any(labels.get(key) != value for key, value in expected_labels.items()):
                failures.append(f"平台唱歌文案不统一：{labels}")
        if window.live_mod_name.text() != "房管唱歌免费":
            failures.append(f"房管唱歌免费文案错误：{window.live_mod_name.text()}")
        from PySide6.QtCore import QPoint
        right_edges = []
        for name in ("welcome_on", "gift_on", "follow_on", "require_gift", "moderator_free"):
            widget = getattr(window, name)
            right_edges.append(widget.mapToGlobal(QPoint(0, 0)).x() + widget.width())
        if right_edges[0] != right_edges[2] or right_edges[2] != right_edges[4]:
            failures.append(f"左列开关右边缘没有对齐：{right_edges}")
        if right_edges[1] != right_edges[3]:
            failures.append(f"右列开关右边缘没有对齐：{right_edges}")
        if window.live_mod_name.width() < window.live_mod_name.sizeHint().width():
            failures.append("房管唱歌免费文案被压缩")

        saved_dialogs = []

        class FakeSaveDialog:
            def __init__(self, parent, ok, rows, error=""):
                saved_dialogs.append((ok, dict(rows), error))

            def exec(self):
                return 0

        window.require_gift.setChecked(True)
        window.moderator_free.setChecked(True)
        window.gift_voice.setChecked(True)
        window.cost_label.setText("37")
        module.SaveDialog = FakeSaveDialog
        module.post_json = lambda *args, **kwargs: {"ok": True}
        module.save_reply_voice = lambda on: None
        module.save_mic_enabled = lambda on: None
        window.save()
        if not saved_dialogs or not saved_dialogs[-1][0]:
            failures.append(f"主面板保存没有成功：{saved_dialogs}")
        else:
            summary = saved_dialogs[-1][1]
            expected_summary = {
                "唱歌礼物": "开",
                "房管唱歌免费": "开",
                "唱歌费用": "37",
            }
            for label, expected in expected_summary.items():
                if summary.get(label) != expected:
                    failures.append(f"保存摘要 {label} 应为 {expected}，实际 {summary.get(label)!r}")
        window.deleteLater()
        app.processEvents()
    finally:
        urllib.request.urlopen = real_urlopen
    return failures


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    old_pin_file = console_state.PIN_FILE
    old_float_file = float_style.FILE
    with tempfile.TemporaryDirectory(prefix="stepper-controls-") as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        console_state.PIN_FILE = os.path.join(tmp, "window_pin.json")
        float_style.FILE = os.path.join(tmp, "float_style.json")
        numeric = {key for key, spec in settings.SCHEMA.items() if spec["type"] in (int, float)}
        if numeric != set(settings.NUMERIC_BOUNDS):
            failures.append("数值项与范围表不一致：" + str(numeric ^ set(settings.NUMERIC_BOUNDS)))
        if numeric != set(EXPECTED_UNITS):
            failures.append("数值项与单位表不一致：" + str(numeric ^ set(EXPECTED_UNITS)))
        unit_positions = set()
        for key in sorted(numeric):
            low, high, step = settings.NUMERIC_BOUNDS[key]
            expected_unit = EXPECTED_UNITS.get(key, "")
            if expected_unit and expected_unit not in KNOWN_UNITS:
                failures.append(f"{key} 使用了没登记的单位 {expected_unit!r}")
            label = console_settings.label_for(key)
            if UNIT_IN_LABEL.search(label):
                failures.append(f"{key} 的名称仍带括号单位：{label!r}")
            spec = settings.SCHEMA[key]
            if (spec["min"], spec["max"], spec["step"]) != (low, high, step):
                failures.append(
                    f"{key} 范围不是单一来源：{spec['min']}–{spec['max']}/{spec['step']} "
                    f"!= {low}–{high}/{step}")
            if str(spec.get("unit") or "") != expected_unit:
                failures.append(f"{key} 单位应为 {expected_unit!r}，实际 {spec.get('unit')!r}")
            changes = []
            hints = []
            widget = Stepper(key, lambda k, value, target=changes: target.append(value),
                             on_invalid=hints.append)
            widget.show()
            app.processEvents()
            if not isinstance(widget.minus, VectorButton) or not isinstance(widget.plus, VectorButton):
                failures.append(f"{key} 加减不是矢量按钮")
            if not isinstance(widget.value_edit, QLineEdit):
                failures.append(f"{key} 不能直接编辑")
            if widget.step != step:
                failures.append(f"{key} 步长 {widget.step} != {step}")
            unit_label = getattr(widget, "unit_label", None)
            if expected_unit:
                if unit_label is None:
                    failures.append(f"{key} 数值右侧没有单位 {expected_unit}")
                else:
                    if unit_label.text() != expected_unit:
                        failures.append(f"{key} 单位文字错误：{unit_label.text()!r}")
                    if len({part.height() for part in (
                            widget.minus, widget.value_edit, unit_label, widget.plus)}) != 1:
                        failures.append(
                            f"{key} 按钮 / 数值 / 单位高度不一致："
                            f"{[part.height() for part in (widget.minus, widget.value_edit, unit_label, widget.plus)]}")
                    if len({part.y() for part in (
                            widget.minus, widget.value_edit, unit_label, widget.plus)}) != 1:
                        failures.append(
                            f"{key} 按钮 / 数值 / 单位没有垂直居中："
                            f"{[part.y() for part in (widget.minus, widget.value_edit, unit_label, widget.plus)]}")
                    if not (widget.value_edit.geometry().right() < widget.plus.x()
                            < unit_label.x()):
                        failures.append(f"{key} x 顺序必须是 数值 < 加 < 单位")
                    unit_positions.add((unit_label.x(), unit_label.y()))
            elif unit_label is not None:
                failures.append(f"{key} 没有单位却显示了单位 {unit_label.text()!r}")
            widget.minus.click()
            widget.plus.click()
            if len(changes) != 2:
                failures.append(f"{key} 点击加减没有产生两次回调")
            before = widget._value
            before_text = widget.value_edit.text()
            widget.value_edit.setText("不是数字")
            widget.value_edit.editingFinished.emit()
            if widget._value != before or widget.value_edit.text() != before_text:
                failures.append(f"{key} 非法文本没有恢复有效值")
            if not hints or "请输入" not in hints[-1]:
                failures.append(f"{key} 非法文本没有提示：{hints[-1:]!r}")
            widget.value_edit.setText(str(high + 1000))
            widget.value_edit.editingFinished.emit()
            if widget._value != before:
                failures.append(f"{key} 越界没有恢复旧有效值 {before}，实际 {widget._value}")
            if len(changes) != 2:
                failures.append(f"{key} 越界产生了新的保存回调：{changes}")
            if not hints or "范围" not in hints[-1]:
                failures.append(f"{key} 超上限没有提示：{hints[-1:]!r}")
            widget.value_edit.setText(str(low - 1000))
            widget.value_edit.editingFinished.emit()
            if widget._value != before:
                failures.append(f"{key} 下限越界没有恢复旧有效值 {before}，实际 {widget._value}")
            if len(changes) != 2:
                failures.append(f"{key} 下限越界产生了新的保存回调：{changes}")
            if not hints or "范围" not in hints[-1]:
                failures.append(f"{key} 低下限没有提示：{hints[-1:]!r}")
            widget.deleteLater()
            app.processEvents()
        if len(unit_positions) > 1:
            failures.append(f"不同数值项的单位没有落在同一位置：{sorted(unit_positions)}")
        failures.extend(check_console_cost(app))
    console_state.PIN_FILE = old_pin_file
    float_style.FILE = old_float_file
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print(f"数值控件测试通过：{len(numeric)} 项设置及主面板唱歌费用的范围 / 步长 / 开关保留 / 保存摘要；"
          "单位完整可见")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
