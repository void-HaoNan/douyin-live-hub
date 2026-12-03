"""首次向导的真实控件流程测试。"""
from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QWidget

import console_settings
import console_wizard
from console_shell import ThemeAwareDialog
from lib import settings, setup_check, theme


class Host(QWidget):
    def __init__(self):
        super().__init__()
        self.switch_calls = []
        self.float_calls = []
        self.panel_syncs = 0
        self.freq_syncs = 0

    def _sync_panel_controls(self):
        self.panel_syncs += 1

    def _sync_frequency_lock(self):
        self.freq_syncs += 1

    def _run_bg(self, fn, done):
        try:
            result, error = fn(), None
        except Exception as exc:  # noqa: BLE001 - 和后台上落通道保持一致
            result, error = None, exc
        done(result, error)

    def _asr_service_choices(self, vendor="", mode="", authorization=None):
        from lib import asr_matrix

        vendor = str(vendor or "")
        if not vendor:
            return [("auto", "自动")]
        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, False, auth.get(item["key"])))
            for item in asr_matrix.services(vendor, str(mode or "stream"))]

    def set_mic_enabled(self, on):
        self.switch_calls.append(("mic", bool(on)))

    def set_reply_voice(self, on):
        self.switch_calls.append(("reply", bool(on)))

    def set_chat_recall(self, on):
        self.switch_calls.append(("chat_recall", bool(on)))

    def _set_player_float(self, on):
        self.float_calls.append(bool(on))

    def _player_float_alive(self):
        return next((on for on in reversed(self.float_calls)), False)


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    asr_state = {"value": {"ok": True, "authorization": {}}}

    def fake_get(url, **kwargs):
        if url.endswith("/asr/state"):
            return asr_state["value"]
        return {"mode": "douyin", "douyin_room": "123", "bilibili_room": ""}

    console_wizard.get_json = fake_get
    posts = []
    post_state = {"fail": set(), "raise": set()}

    def fake_post(url, payload):
        posts.append(url)
        tail = url.rsplit("/", 1)[-1]
        if tail in post_state["raise"]:
            raise RuntimeError(f"{tail}-down")
        if tail in post_state["fail"]:
            return {"ok": False, "error": f"{tail}-down"}
        return {"ok": True}

    console_wizard.post_json = fake_post
    setup_check.check_all = lambda: {"items": []}
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        theme.FILE = os.path.join(tmp, "theme.json")
        dialog = console_wizard.SetupWizardDialog(Host())
        if not isinstance(dialog, ThemeAwareDialog):
            failures.append("首次向导没有使用共享 ThemeAwareDialog")
        if dialog._source_touched:
            failures.append("自动载入直播间被当成用户修改")
        dialog._finish()
        if any(url.endswith("/live/source") for url in posts):
            failures.append("无修改完成向导仍然提交直播源")
        posts.clear()
        host = Host()
        dialog = console_wizard.SetupWizardDialog(host)
        if dialog.stack.count() != 4:
            failures.append("向导不是四个可配置步骤")
        steppers = dialog.stack.widget(2).findChildren(console_settings.Stepper)
        if len(steppers) < 4:
            failures.append(f"向导没有复用统一 Stepper：只找到 {len(steppers)} 个")
        for stepper in steppers:
            expected = str(settings.SCHEMA[stepper.key].get("unit") or "")
            if expected and (stepper.unit_label is None
                             or stepper.unit_label.text() != expected):
                failures.append(f"向导 {stepper.key} 没有把单位放到数值右侧")
        gain = next((stepper for stepper in steppers if stepper.key == "voice.gain"), None)
        if gain is not None:
            before = gain._value
            gain.value_edit.setText("不是数字")
            gain.value_edit.editingFinished.emit()
            if gain._value != before:
                failures.append("向导非法数值没有恢复有效值")
            if "请输入" not in dialog.error.text():
                failures.append(f"向导非法数值没有提示：{dialog.error.text()!r}")
        custom_edits = dialog.stack.widget(1).findChildren(console_wizard.QLineEdit)
        if len(custom_edits) != 3 or any(not edit.isHidden() for edit in custom_edits):
            failures.append("向导没有按需隐藏自定义连接字段")
        model_provider = dialog.stack.widget(1).findChildren(console_wizard.NoWheelCombo)[0]
        if model_provider.findData("custom") < 0:
            model_provider.addItem("自定义连接", "custom")
        model_provider.setCurrentIndex(model_provider.findData("custom"))
        if any(edit.isHidden() for edit in custom_edits):
            failures.append("向导选择自定义后没有显示连接字段")
        model_provider.setCurrentIndex(0)
        dialog.stack.setCurrentIndex(0)
        theme.update({"appearance": "dark", "accent": "#39c5bb"})
        dialog.show()
        app.processEvents()
        dialog.restyle()
        app.processEvents()
        if not dialog.isVisible():
            failures.append("切到暗色外观把首次向导关掉了")
        if dialog.stack.count() != 4:
            failures.append("切到暗色外观后向导步骤数量变了")
        if "QFrame#card{background:#ffffff" in dialog.styleSheet().replace(" ", ""):
            failures.append("首次向导暗色下仍是硬编码白卡")
        theme.update({"appearance": "light"})
        dialog.restyle()
        dialog.douyin_room.setText("456")
        dialog._next_step()
        if dialog.stack.currentIndex() != 1:
            failures.append("合法房间号没有进入模型步骤")
        dialog.asr_mode.setCurrentIndex(dialog.asr_mode.findData("file"))
        service_combo = dialog.service
        service_items = {service_combo.itemData(index): service_combo.model().item(index)
                         for index in range(service_combo.count())}
        if service_items.get("auto") is not None and service_items["auto"].isEnabled():
            failures.append("向导当前模式没有已接入服务时 auto 仍可选")
        for key in ("xf_file_fast", "xf_file_large"):
            if key in service_items and service_items[key].isEnabled():
                failures.append(f"向导未接入的 {key} 仍可选")
        dialog._next_step()
        if dialog.stack.currentIndex() != 1:
            failures.append("向导无可用识别服务仍进入下一步")
        if "没有已接入" not in dialog.error.text():
            failures.append(f"向导无可用识别服务没有给人话：{dialog.error.text()!r}")
        dialog.asr_mode.setCurrentIndex(dialog.asr_mode.findData("stream"))
        dialog.vendor.setCurrentIndex(dialog.vendor.findData("doubao"))
        dialog._next_step()
        if dialog.stack.currentIndex() != 2:
            failures.append("没有进入回复体验步骤")
        if "回复最多" not in dialog.context_note.text() or "主动间隔" not in dialog.context_note.text():
            failures.append(f"向导回复体验没有显示最终主动发言参数：{dialog.context_note.text()!r}")
        min_gap = next(stepper for stepper in steppers if stepper.key == "chat.min_gap")
        min_gap.value_edit.setText("0")
        min_gap.value_edit.editingFinished.emit()
        if "主动发言关" not in dialog.context_note.text() or "间隔 0 秒" not in dialog.context_note.text():
            failures.append(f"向导间隔 0 没有显示主动发言关闭：{dialog.context_note.text()!r}")
        min_gap.value_edit.setText("900")
        min_gap.value_edit.editingFinished.emit()
        from lib import reply_performance
        expected = reply_performance.effective(
            dialog.session.original | dialog.session.pending)["active_gap"]
        if f"间隔 {expected:g} 秒" not in dialog.context_note.text() or expected <= 600:
            failures.append(f"向导 900 秒仍被截断或手算倍率错误：{dialog.context_note.text()!r}")
        min_gap.value_edit.setText("45")
        min_gap.value_edit.editingFinished.emit()
        rate = next(stepper for stepper in steppers if stepper.key == "danmaku.reply_per_minute")
        rate.value_edit.setText("20")
        rate.value_edit.editingFinished.emit()
        if "弹幕 20 条/分" not in dialog.context_note.text():
            failures.append(f"向导回复额度修改没有立即刷新：{dialog.context_note.text()!r}")
        dialog.context.setCurrentIndex(dialog.context.findData("minimal"))
        if "最多 1 句" not in dialog.context_note.text() or "精简上下文" not in dialog.context_note.text():
            failures.append(f"向导上下文档位没有刷新最终句数：{dialog.context_note.text()!r}")
        dialog._next_step()
        if dialog.stack.currentIndex() != 3:
            failures.append("没有进入完成步骤")
        host.switch_calls.clear()
        host.float_calls.clear()
        dialog.session.set("mic.enabled", False)
        dialog.session.set("voice.reply", False)
        dialog.session.set("chat.recall", False)
        dialog.session.set("ui.float_player", False)
        dialog._finish()
        if set(host.switch_calls) != {("mic", False), ("reply", False), ("chat_recall", False)}:
            failures.append(f"向导保存没有调用真实启停：{host.switch_calls}")
        if host.float_calls != [False]:
            failures.append(f"向导没有按真实控制应用浮动窗：{host.float_calls}")
        if host.panel_syncs <= 0 or host.freq_syncs <= 0:
            failures.append("向导保存后没有同步主面板与回复节奏")
        if not any(url.endswith("/live/source") for url in posts):
            failures.append("真正修改直播源后没有同步")
        if not any(url.endswith("/app/config") for url in posts):
            failures.append("向导成功流程没有提交 /app/config")
        if not any(url.endswith("/mic/reload") for url in posts):
            failures.append("向导成功流程没有提交 /mic/reload")
        if dialog.result() != 1:
            failures.append("完成并应用没有关闭向导")
        if settings.get("voice.context_profile") != "minimal":
            failures.append("向导选择的上下文档位没有保存")
        if settings.get("voice.direct_context") != 8:
            failures.append("向导选择的上下文派生值没有保存")
        dialog.deleteLater()
        app.processEvents()

        settings.set("voice.asr_vendor", "xunfei")
        settings.set("voice.asr_mode", "stream")
        settings.set("voice.asr_service", "auto")
        titles = console_wizard.SetupWizardDialog(Host())
        titles.show()
        app.processEvents()
        combo = titles.service
        rtasr_index = combo.findData("xf_rtasr_llm")
        llm2_index = combo.findData("xf_iat_llm_2")
        classic_index = combo.findData("xf_iat_classic")
        if rtasr_index < 0 or not combo.model().item(rtasr_index).isEnabled():
            failures.append("向导 RTASR 已接入却不可选")
        if llm2_index < 0 or "（未接入）" not in combo.itemText(llm2_index):
            failures.append("向导未接入服务没有未接入标签")
        elif combo.model().item(llm2_index).isEnabled():
            failures.append("向导未接入服务仍可选")
        if classic_index < 0 or "仅整段" in combo.itemText(classic_index):
            failures.append("向导麦克风里的 classic 不应标仅整段")
        titles.deleteLater()
        app.processEvents()

        from unittest import mock

        settings.set("chat.auto_frequency", True)
        settings.set("chat.min_gap", 50)
        with mock.patch("lib.speech_pace.auto_level", return_value="chatty"):
            auto = console_wizard.SetupWizardDialog(Host())
        if auto.context.isEnabled() or auto.context.currentData() != "full":
            failures.append("向导自动调频没有显示实际上下文档位并禁用选择")
        if "自动 · 当前爱说" not in auto.context_note.text():
            failures.append(f"向导自动调频没有显示实际说明：{auto.context_note.text()!r}")
        auto.deleteLater()
        app.processEvents()
        settings.set("chat.auto_frequency", False)

        def check_finish_retry(tail, setup):
            posts.clear()
            post_state["fail"] = set()
            post_state["raise"] = set()
            if tail == "source":
                post_state["raise"] = {"source"}
            else:
                post_state["fail"] = {tail}
            wizard = console_wizard.SetupWizardDialog(Host())
            setup(wizard)
            wizard._finish()
            if wizard.result() == 1:
                failures.append(f"{tail} 失败仍显示完成并关闭")
            if "失败" not in wizard.error.text():
                failures.append(f"{tail} 失败没有保留错误提示：{wizard.error.text()!r}")
            post_state["fail"].clear()
            post_state["raise"].clear()
            posts.clear()
            wizard._finish()
            if wizard.result() != 1:
                failures.append(f"{tail} 失败后重试成功仍未关闭")
            if not any(url.endswith("/" + tail) for url in posts):
                failures.append(f"{tail} 重试没有再次提交：{posts}")
            wizard.deleteLater()
            app.processEvents()

        check_finish_retry("source", lambda w: w.douyin_room.setText("789"))
        check_finish_retry("config", lambda w: None)
        check_finish_retry("reload", lambda w: w.session.set("mic.enabled", True))

        late = console_wizard.SetupWizardDialog(Host())
        late.show()
        app.processEvents()
        captured = {}
        real_run = late.host._run_bg
        late.host._run_bg = lambda fn, done: captured.update(done=done)
        late._finish()
        late.host._run_bg = real_run
        late.reject()
        late.deleteLater()
        app.processEvents()
        try:
            captured["done"](None, RuntimeError("late-failure"))
            captured["done"](None, None)
        except Exception as error:  # noqa: BLE001 - 测的就是关闭后回调不能碰已销毁控件
            failures.append(f"向导关闭后的后台回调访问了已销毁控件：{error}")
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("首次向导测试通过：直播源 / 模型识别 / 回复体验 / 完成保存")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
