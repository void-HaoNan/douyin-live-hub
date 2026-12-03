"""新设置窗口的真实控件测试：导航、搜索、档位联动与保存。"""
from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QLabel, QWidget

import console_settings
from console_shell import ThemeAwareDialog
from lib import settings, settings_catalog, theme


class Host(QWidget):
    def __init__(self):
        super().__init__()
        self.widget = self
        self.status = QLabel()
        self.float_calls = []
        self.switch_calls = []
        self.asr_modes = []
        self.panel_syncs = 0
        self.freq_syncs = 0

    def _run_bg(self, fn, done):
        try:
            result, error = fn(), None
        except Exception as exc:  # noqa: BLE001 - 和后台上落通道保持一致
            result, error = None, exc
        done(result, error)

    def set_mic_enabled(self, on):
        self.switch_calls.append(("mic", bool(on)))

    def set_reply_voice(self, on):
        self.switch_calls.append(("reply", bool(on)))

    def set_chat_recall(self, on):
        self.switch_calls.append(("chat_recall", bool(on)))

    def _asr_service_choices(self, vendor="", mode="", authorization=None):
        self.asr_modes.append((vendor, mode))
        from lib import asr_matrix

        vendor = str(vendor or "")
        if not vendor:
            return [("auto", "自动")]
        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, False, auth.get(item["key"])))
            for item in asr_matrix.services(vendor, str(mode or "stream"))]

    def _desktop_service_choices(self, vendor="", authorization=None):
        from lib import asr_matrix

        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, True, auth.get(item["key"])))
            for item in asr_matrix.services(str(vendor or "doubao"), "stream")]

    def _sync_frequency_lock(self):
        self.freq_syncs += 1
        return []

    def _sync_panel_controls(self):
        self.panel_syncs += 1

    def _set_player_float(self, on):
        self.float_calls.append(("player", bool(on)))

    def _set_chat_float(self, channel, on):
        self.float_calls.append((channel, bool(on)))

    def _player_float_alive(self):
        return next((on for kind, on in reversed(self.float_calls) if kind == "player"), False)

    def _chat_float_open(self, channel):
        return next((on for name, on in reversed(self.float_calls) if name == channel), False)

    def frameGeometry(self):
        return self.widget.frameGeometry()

    def open_theme_dialog(self):
        return None

    def open_setup_wizard(self):
        return None


def fake_get(url):
    if url.endswith("/live/source"):
        return {"mode": "douyin", "douyin_room": getattr(fake_get, "room", "123"),
                "bilibili_room": ""}
    if url.endswith("/capture/state"):
        return {"captures": {"douyin": {"alive": True, "pid": 1}}}
    if url.endswith("/netease/status"):
        return {"logged_in": False}
    if url.endswith("/app/version"):
        return {"update": {"ok": True, "local": "1", "latest": "1"}}
    return {}


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    host = Host()
    console_settings.get_json = lambda url, **kwargs: fake_get(url)
    console_settings.post_json = lambda url, payload: {"ok": True}
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        theme.FILE = os.path.join(tmp, "theme.json")
        dialog = console_settings.SettingsDialog(host)
        if not isinstance(dialog, ThemeAwareDialog):
            failures.append("设置窗口没有使用共享 ThemeAwareDialog")
        if dialog.nav.count() != 6 or dialog.stack.count() != 6:
            failures.append("六个任务域没有完整建立")
        if set(dialog._controls) != set(settings_catalog.visible_keys()):
            missing = set(settings_catalog.visible_keys()) - set(dialog._controls)
            extra = set(dialog._controls) - set(settings_catalog.visible_keys())
            failures.append(f"控件与目录不一致：缺 {missing}，多 {extra}")
        custom_keys = ("llm.base_url", "llm.api_key", "llm.model")
        if any(not dialog._controls[key].isHidden() for key in custom_keys):
            failures.append("未选择自定义连接时仍显示手填字段")
        provider = dialog._controls["llm.chat_provider"]
        if provider.findData("custom") < 0:
            provider.addItem("自定义连接", "custom")
        provider.setCurrentIndex(provider.findData("custom"))
        if any(dialog._controls[key].isHidden() for key in custom_keys):
            failures.append("选择自定义连接后没有显示手填字段")
        if dialog._save(False):
            failures.append("不完整的自定义连接仍能保存")
        provider.setCurrentIndex(provider.findData(""))
        mode_combo = dialog._controls["voice.asr_mode"]
        mode_combo.setCurrentIndex(mode_combo.findData("file"))
        if not host.asr_modes or host.asr_modes[-1][1] != "file":
            failures.append("识别模式切换没有按待保存模式重建服务清单")
        vendor_combo = dialog._controls["voice.asr_vendor"]
        vendor_combo.setCurrentIndex(vendor_combo.findData(""))
        if not mode_combo.isHidden():
            failures.append("跟随 AstrBot 时仍显示无效的厂商识别模式")
        vendor_combo.setCurrentIndex(vendor_combo.findData("xunfei"))
        mode_combo.setCurrentIndex(mode_combo.findData("stream"))
        dialog.search.setText("回复延迟")
        if dialog.stack.currentIndex() != 2:
            failures.append("搜索没有定位到声音与识别")
        dialog.search.clear()
        # 外观模式热切换：只重刷样式，不关闭设置窗口、不丢页面
        theme.update({"appearance": "dark", "accent": "#39c5bb"})
        dialog.show()
        app.processEvents()
        dialog.restyle()
        app.processEvents()
        if not dialog.isVisible():
            failures.append("切到暗色外观把设置窗口关掉了")
        if dialog.nav.count() != 6 or dialog.stack.count() != 6:
            failures.append("切到暗色外观后设置页面数量变了")
        dark_qss = dialog.styleSheet().replace(" ", "")
        if "QFrame#card{background:#ffffff" in dark_qss:
            failures.append("设置窗口暗色下仍是硬编码白卡")
        theme.update({"appearance": "light"})
        dialog.restyle()
        frequency = dialog._controls["chat.frequency"]
        frequency.setCurrentIndex(frequency.findData("chatty"))
        if dialog.session.get("voice.context_profile") != "full":
            failures.append("说话频率没有联动上下文档位")
        combo = dialog._controls["voice.context_profile"]
        if combo.currentData() != "full":
            failures.append("上下文档位控件没有同步联动值")
        dialog._set("chat.auto_frequency", True)
        if frequency.isEnabled() or combo.isEnabled():
            failures.append("自动调频时仍可编辑会被覆盖的手动档位")
        if "自动" not in dialog.context_note.text():
            failures.append("自动调频没有显示实际输出说明")
        dialog._set("chat.auto_frequency", False)
        frequency.setCurrentIndex(frequency.findData("normal"))
        combo.setCurrentIndex(combo.findData("minimal"))
        if dialog.session.get("voice.direct_context") != 8:
            failures.append("精简上下文没有联动对话条数")
        if dialog.session.get("live.total_chars") != 220:
            failures.append("精简上下文没有联动总预算")
        if "最近 8 条" not in dialog.context_note.text():
            failures.append("上下文档位说明没有更新")
        if "项未保存" not in dialog.dirty.text():
            failures.append("改动后没有未保存提示")
        dialog.douyin_room.setText("123")
        if not dialog._save(False):
            failures.append("合法设置没有保存成功")
        if dialog.session.changed_keys():
            failures.append("保存后仍有未保存项")
        dialog.session.set("ui.float_player", False)
        dialog.session.set("ui.float_chat_mic", True)
        dialog.session.set("ui.float_chat_live", True)
        dialog._save(False)
        expected_floats = [("player", False), ("mic", True), ("live", True)]
        if host.float_calls != expected_floats:
            failures.append(f"悬浮窗保存没有调用真实开关：{host.float_calls}")

        host.switch_calls.clear()
        dialog.session.set("mic.enabled", False)
        dialog.session.set("voice.reply", False)
        if not dialog._save(False):
            failures.append("麦克风/语音回复开关保存失败")
        if set(host.switch_calls) != {("mic", False), ("reply", False)}:
            failures.append(f"设置保存没有调用真实启停：{host.switch_calls}")
        settings.set("mic.enabled", True)
        settings.set("voice.reply", True)

        # 主动发言：设置页只显示统一回复性能的最终值，保存走真实控制。
        from unittest import mock

        dialog.nav.setCurrentRow(1)
        app.processEvents()
        if not hasattr(dialog, "rhythm_note"):
            failures.append("回复节奏没有最终生效值说明")
        else:
            dialog._set("chat.frequency", "chatty")
            text = dialog.rhythm_note.text()
            for token in ("完整上下文", "最多 4 句", "间隔 27 秒",
                          "弹幕 12 条/分", "主动发言开"):
                if token not in text:
                    failures.append(f"回复节奏说明缺少 {token!r}：{text!r}")
            dialog._set("chat.min_gap", 0)
            text = dialog.rhythm_note.text()
            if "主动发言关" not in text or "间隔 0 秒" not in text:
                failures.append(f"间隔 0 没有显示主动发言关闭：{text!r}")
            if "间隔 27 秒" in text:
                failures.append(f"间隔 0 仍显示已生效间隔：{text!r}")
            dialog._set("chat.min_gap", 900)
            text = dialog.rhythm_note.text()
            if "间隔 540 秒" not in text:
                failures.append(f"900 秒间隔仍被截断或手算倍率错误：{text!r}")
            dialog._set("chat.min_gap", 45)
            dialog._set("danmaku.reply_per_minute", 20)
            dialog._set("mic.reply_per_minute", 9)
            text = dialog.rhythm_note.text()
            if "弹幕 20 条/分" not in text or "麦克风 9 条/分" not in text:
                failures.append(f"回复额度修改没有立即刷新说明：{text!r}")
        if dialog._controls["chat.min_gap"].high <= 600:
            failures.append(f"主动间隔输入上限仍是 {dialog._controls['chat.min_gap'].high}")
        with mock.patch("lib.speech_pace.auto_level", return_value="chatty"):
            dialog._set("chat.auto_frequency", True)
            text = dialog.rhythm_note.text() if hasattr(dialog, "rhythm_note") else ""
            frequency = dialog._controls["chat.frequency"]
            if frequency.currentData() != "chatty" or frequency.isEnabled():
                failures.append("自动调频没有显示实际档位并禁用选择")
            if "自动 · 当前爱说" not in text:
                failures.append(f"自动调频说明没有显示实际档位：{text!r}")
        dialog._set("chat.auto_frequency", False)

        host.switch_calls.clear()
        dialog.session.set("chat.recall", False)
        if not dialog._save(False):
            failures.append("主动发言开关保存失败")
        if ("chat_recall", False) not in host.switch_calls:
            failures.append(f"主动发言保存没有走真实控制：{host.switch_calls}")
        if host.panel_syncs <= 0 or host.freq_syncs <= 0:
            failures.append("设置保存后没有同步主面板与回复节奏")
        settings.set("chat.recall", True)

        gain = dialog._controls["voice.gain"]
        before_value = gain._value
        pending_before = set(dialog.session.changed_keys())
        gain.value_edit.setText("不是数字")
        gain.value_edit.editingFinished.emit()
        if "请输入" not in dialog.dirty.text():
            failures.append(f"非法数字提示被覆盖：{dialog.dirty.text()!r}")
        if set(dialog.session.changed_keys()) != pending_before:
            failures.append("非法数字产生了新的未保存项")
        gain.value_edit.setText(str(gain.high + 100))
        gain.value_edit.editingFinished.emit()
        if gain._value != before_value:
            failures.append(f"越界没有恢复旧有效值：{gain._value}")
        if "范围" not in dialog.dirty.text():
            failures.append(f"越界提示被覆盖：{dialog.dirty.text()!r}")
        if "voice.gain" in dialog.session.changed_keys():
            failures.append("越界产生了新的未保存项")

        original_invalid = dialog._invalid_value
        invalid_messages = []
        dialog._invalid_value = lambda key, message: (
            invalid_messages.append((key, message)), original_invalid(key, message))[1]
        gain.value_edit.setText("还是不是数字")
        gain.value_edit.returnPressed.emit()
        gain.value_edit.returnPressed.emit()
        dialog._invalid_value = original_invalid
        if len(invalid_messages) != 1:
            failures.append(f"重复 returnPressed 提示了 {len(invalid_messages)} 次")

        fake_get.room = ""
        blank = console_settings.SettingsDialog(host)
        blank.show()
        app.processEvents()
        if blank._source_touched:
            failures.append("空房间号在打开时被当成用户修改")
        blank.session.set("voice.gain", 2.5)
        if not blank._save(False):
            failures.append("未修改直播源时，空房间号阻止了本地设置保存")
        if settings.get("voice.gain") != 2.5:
            failures.append("空房间号时本地设置没有保存")
        blank.deleteLater()
        app.processEvents()
        fake_get.room = "123"

        fake_posts = []
        real_post_json = console_settings.post_json

        def failing_post(url, payload=None):
            fake_posts.append(url)
            if url.endswith("/live/source"):
                return {"ok": False, "error": "live-source-down"}
            return {"ok": True}

        console_settings.post_json = failing_post
        failed_source = console_settings.SettingsDialog(host)
        failed_source.show()
        app.processEvents()
        failed_source.douyin_room.setText("456")
        accepted = failed_source._save(True)
        console_settings.post_json = real_post_json
        if accepted:
            failures.append("直播源保存失败仍报告成功")
        if failed_source.result() == 1:
            failures.append("直播源保存失败仍关闭了设置窗")
        if failed_source._source_origin.get("douyin_room") != "123":
            failures.append("直播源保存失败却提前更新了原始值")
        if not failed_source._source_touched:
            failures.append("直播源保存失败却提前清掉了修改标记")
        if "失败" not in failed_source.dirty.text() and "未保存" not in failed_source.dirty.text():
            failures.append(f"直播源保存失败没有保留 dirty：{failed_source.dirty.text()!r}")
        failed_source.deleteLater()
        app.processEvents()
        from unittest import mock

        vision = {"base": "https://vision.test", "key": "test", "model": "current-vision"}
        with mock.patch("lib.llm_pick.conn", return_value=vision) as choose, \
                mock.patch("lib.appconfig.apply_to_files"):
            dialog._sync_after_save(["vision.provider"], dialog._source_payload(), False)
            if not choose.called:
                failures.append("恢复默认识图提供商时没有重新解析连接")
        dialog.deleteLater()
        app.processEvents()

        settings.update_many({"chat.auto_frequency": True, "chat.min_gap": 50,
                              "chat.recall": True})
        with mock.patch("lib.speech_pace.auto_level", return_value="chatty"):
            auto_dialog = console_settings.SettingsDialog(host)
        auto_frequency = auto_dialog._controls["chat.frequency"]
        if auto_frequency.currentData() != "chatty" or auto_frequency.isEnabled():
            failures.append("设置页打开时没有显示自动调频的实际档位并禁用选择")
        auto_text = auto_dialog.rhythm_note.text() if hasattr(auto_dialog, "rhythm_note") else ""
        if "自动 · 当前爱说" not in auto_text or "间隔 30 秒" not in auto_text:
            failures.append(f"设置页打开时回复节奏没有显示自动实际值：{auto_text!r}")
        auto_dialog.deleteLater()
        settings.update_many({"chat.auto_frequency": False})
        app.processEvents()
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("设置窗口测试通过：导航 / 搜索 / 档位联动 / 未保存提示 / 保存")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
