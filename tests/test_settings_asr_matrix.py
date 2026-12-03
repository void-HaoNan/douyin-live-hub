"""M5 设置页能力矩阵：/asr/state 真实状态、参数显隐、两路独立与保存重载。

只开离屏设置窗口，不碰真实设置、服务或密钥：
- 能力矩阵卡的授权/运行状态必须来自 _run_bg + get_json(/asr/state)；
- 矩阵只显示密钥名称，不显示任何密钥值；
- 麦克风与电脑声音的下拉、参数显隐互不影响；
- 未接入服务不可选，讯飞 RTASR 显示「由服务端自动断句」；
- 保存后分别走 /mic/reload 与电脑声音重载。
"""
from __future__ import annotations

import copy
import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QLabel, QWidget

import console_settings
from lib import asr_matrix, settings

SECRET = "sk-matrix-must-never-render-0123456789"

ASR_STATE = {
    "ok": True,
    "asr": {"vendor": "tencent", "mode": "stream", "service": "tx_stream_2"},
    "stream_active": True,
    "stream_service": "tx_stream_2",
    "stream_engine": "16k_zh_en_2.0",
    "last_route": {"vendor": "tencent", "mode": "stream",
                   "service": "tx_stream_2", "engine": "16k_zh_en_2.0",
                   "at": 1700000000.0},
    "authorization": {"tx_stream_2": "已授权", "db_stream": "未授权"},
    "api_key": SECRET,
    "keys": {"tx_stream_2": SECRET},
}
CURRENT_STATE = {"value": copy.deepcopy(ASR_STATE)}


class Host(QWidget):
    def __init__(self):
        super().__init__()
        self.widget = self
        self.status = QLabel()
        self.background_calls = 0
        self.posts = []
        self.switches = []

    def _run_bg(self, fn, done):
        self.background_calls += 1
        done(fn(), None)

    def set_mic_enabled(self, on):
        self.switches.append(("mic", bool(on)))

    def set_reply_voice(self, on):
        self.switches.append(("reply", bool(on)))

    def _asr_service_choices(self, vendor="", mode="", authorization=None):
        vendor = str(vendor or "")
        if not vendor:
            return [("auto", "自动"), ("astrbot-current", "AstrBot 当前识别")]
        mode = str(mode or "stream")
        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, False, auth.get(item["key"])))
            for item in asr_matrix.services(vendor, mode)]

    def _desktop_service_choices(self, vendor="", authorization=None):
        vendor = str(vendor or "doubao")
        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, True, auth.get(item["key"])))
            for item in asr_matrix.services(vendor, "stream")]

    def _sync_frequency_lock(self):
        return None

    def _sync_panel_controls(self):
        return None

    def _set_player_float(self, _on):
        return None

    def _set_chat_float(self, _channel, _on):
        return None

    def _player_float_alive(self):
        return False

    def _chat_float_open(self, _channel):
        return False

    def frameGeometry(self):
        return self.widget.frameGeometry()

    def open_theme_dialog(self):
        return None

    def open_setup_wizard(self):
        return None


def fake_get(url, **_kwargs):
    calls = getattr(fake_get, "calls", [])
    calls.append(url)
    fake_get.calls = calls
    if url.endswith("/asr/state"):
        return copy.deepcopy(CURRENT_STATE["value"])
    if url.endswith("/live/source"):
        return {"mode": "douyin", "douyin_room": "123", "bilibili_room": ""}
    if url.endswith("/capture/state"):
        return {"captures": {"douyin": {"alive": True, "pid": 1}}}
    if url.endswith("/netease/status"):
        return {"logged_in": False}
    return {}


def fake_post(url, payload=None, **_kwargs):
    calls = getattr(fake_post, "calls", [])
    calls.append((url, payload))
    fake_post.calls = calls
    return {"ok": True}


def fail(failures, message):
    failures.append(message)


def items(dialog, key):
    combo = dialog._controls[key]
    return {combo.itemData(index): combo.model().item(index)
            for index in range(combo.count())}


def combo_entry(combo, value):
    index = combo.findData(value)
    if index < 0:
        return None
    return index, combo.itemText(index), combo.model().item(index).isEnabled()


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    console_settings.get_json = fake_get
    console_settings.post_json = fake_post
    fake_post.calls = []
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        settings.set("llm.api_key", SECRET)
        settings.set("desktop.enabled", True)

        dialog = console_settings.SettingsDialog(Host())
        dialog.show()
        app.processEvents()

        rows = getattr(dialog, "matrix_rows", {})
        expected = asr_matrix.rows()
        if len(rows) != len(expected):
            fail(failures, f"能力矩阵没有覆盖全部服务：{len(rows)} != {len(expected)}")
        for item in expected:
            service = item["service"]
            cells = rows.get(service)
            if not cells:
                fail(failures, f"能力矩阵缺服务 {service}")
                continue
            mode_text = "实时" if item["mode"] == "stream" else "文件"
            if mode_text not in cells["mode"].text():
                fail(failures, f"{service} 没有列出模式：{cells['mode'].text()!r}")
            wired_text = "已接入" if item["wired"] else "未接入"
            if cells["wired"].text() != wired_text:
                fail(failures, f"{service} 接入状态错误：{cells['wired'].text()!r}")
            if item["continuous"] and "持续" not in cells["protocol"].text():
                fail(failures, f"{service} 没有标明持续 PCM：{cells['protocol'].text()!r}")
            if item["endpoint"]:
                if item["endpoint"] not in cells["endpoint"].text():
                    fail(failures, f"{service} 断句参数缺失：{cells['endpoint'].text()!r}")
            elif "自动" not in cells["endpoint"].text() and item["mode"] == "stream":
                fail(failures, f"{service} 服务端断句说明缺失：{cells['endpoint'].text()!r}")
            if item["max_sentence"] and item["max_sentence"] not in cells["max_sentence"].text():
                fail(failures, f"{service} 最长一句参数缺失：{cells['max_sentence'].text()!r}")
            for key_name in item["keys"]:
                if key_name not in cells["keys"].text():
                    fail(failures, f"{service} 缺密钥名 {key_name}：{cells['keys'].text()!r}")
            if cells["authorization"].text() not in (
                    asr_matrix.AUTHORIZATION_UNDETECTED,
                    asr_matrix.AUTHORIZATION_GRANTED,
                    asr_matrix.AUTHORIZATION_DENIED):
                fail(failures, f"{service} 授权状态不是真实枚举：{cells['authorization'].text()!r}")

        tx2 = rows.get("tx_stream_2", {})
        db = rows.get("db_stream", {})
        tx1 = rows.get("tx_stream_1", {})
        if tx2 and tx2["authorization"].text() != asr_matrix.AUTHORIZATION_GRANTED:
            fail(failures, f"/asr/state 的已授权没有回填：{tx2['authorization'].text()!r}")
        if db and db["authorization"].text() != asr_matrix.AUTHORIZATION_DENIED:
            fail(failures, f"/asr/state 的未授权没有回填：{db['authorization'].text()!r}")
        if tx1 and tx1["authorization"].text() != asr_matrix.AUTHORIZATION_UNDETECTED:
            fail(failures, f"未出现在状态里的服务不能猜授权：{tx1['authorization'].text()!r}")
        if tx2 and ("流式运行中" not in tx2["runtime"].text()
                    or "16k_zh_en_2.0" not in tx2["runtime"].text()):
            fail(failures, f"真实运行状态没有回填：{tx2['runtime'].text()!r}")
        if tx1 and tx1["runtime"].text() != "未运行":
            fail(failures, f"未运行服务状态错误：{tx1['runtime'].text()!r}")
        matrix_text = " ".join(label.text() for label in dialog.matrix_card.findChildren(QLabel))
        if SECRET in matrix_text:
            fail(failures, "能力矩阵显示了密钥值")
        if not any(url.endswith("/asr/state") for url in getattr(fake_get, "calls", [])):
            fail(failures, "能力矩阵没有读取 /asr/state")
        if dialog.host.background_calls == 0:
            fail(failures, "能力矩阵没有通过 _run_bg 读取状态")

        if "stream" in rows["xf_iat_llm_2"]["protocol"].text():
            fail(failures, f"非持续协议不能显示英文 stream：{rows['xf_iat_llm_2']['protocol'].text()!r}")
        if "文件上传" not in rows["xf_file_fast"]["protocol"].text():
            fail(failures, f"文件协议没有中文：{rows['xf_file_fast']['protocol'].text()!r}")
        if "单次会话" not in rows["xf_iat_classic"]["protocol"].text():
            fail(failures, f"单次连接协议没有中文：{rows['xf_iat_classic']['protocol'].text()!r}")

        if tx2:
            endpoint_text = tx2["endpoint"].text()
            if "生效 600" not in endpoint_text or "桌面当前 600" not in endpoint_text:
                fail(failures, f"腾讯断句没有显示 effective/当前设置：{endpoint_text!r}")
            if "1000" in endpoint_text:
                fail(failures, f"腾讯断句把协议默认 1000 冒充生效值：{endpoint_text!r}")
            max_text = tx2["max_sentence"].text()
            if "生效 8000" not in max_text or "桌面当前 8000" not in max_text:
                fail(failures, f"腾讯最长一句没有显示 effective/当前设置：{max_text!r}")
            if "30000" in max_text:
                fail(failures, f"腾讯最长一句把协议默认 30000 冒充生效值：{max_text!r}")
        dialog._set("desktop.stt_vad_silence", 700)
        if tx2 and "桌面当前 700" not in tx2["endpoint"].text():
            fail(failures, f"修改桌面断句后矩阵没有刷新当前值：{tx2['endpoint'].text()!r}")
        dialog._set("desktop.stt_vad_silence", 600)

        CURRENT_STATE["value"] = {
            "ok": True,
            "stream_active": True,
            "stream_service": "tx_stream_2",
            "stream_engine": "mic-engine",
            "desktop": {"provider": "doubao", "service": "db_stream",
                        "active": True, "engine": "desk-engine"},
            "authorization": {},
        }
        dialog._refresh_asr_matrix()
        if tx2 and ("麦克风" not in tx2["runtime"].text()
                    or "mic-engine" not in tx2["runtime"].text()):
            fail(failures, f"麦克风运行态没有独立表达：{tx2['runtime'].text()!r}")
        if db and ("电脑声音" not in db["runtime"].text()
                   or "desk-engine" not in db["runtime"].text()):
            fail(failures, f"电脑声音运行态没有独立表达：{db['runtime'].text()!r}")

        last_auth = tx2["authorization"].text() if tx2 else ""
        last_runtime = tx2["runtime"].text() if tx2 else ""
        error_cases = (
            ({"ok": False, "reason": "11201 licc failed",
              "asr": {"vendor": "xunfei"}}, ("未授权", "11201")),
            ({"ok": False, "reason": "35001 auth failed",
              "asr": {"vendor": "xunfei"}}, ("密钥", "鉴权")),
            ({"ok": False, "reason": "35002 quota",
              "asr": {"vendor": "xunfei"}}, ("额度",)),
            ({"ok": False, "stream_last_error_hint": "UserNotRegistered",
              "asr": {"vendor": "tencent"}}, ("未授权", "UserNotRegistered")),
            ({"ok": False, "reason": "10163 param validate error",
              "asr": {"vendor": "xunfei"}}, ("协议", "不支持")),
        )
        for bad_state, words in error_cases:
            CURRENT_STATE["value"] = bad_state
            dialog._refresh_asr_matrix()
            text = dialog.matrix_state_label.text()
            if not any(word in text for word in words):
                fail(failures, f"错误没有分类 {words}：{text!r}")
            if "实时结果" in text or "正常" in text:
                fail(failures, f"异常状态仍写成正常：{text!r}")
            if tx2 and (tx2["authorization"].text() != last_auth
                        or tx2["runtime"].text() != last_runtime):
                fail(failures, "读取失败时没有保留上一次行状态")

        CURRENT_STATE["value"] = {
            "ok": False,
            "desktop": {"provider": "tencent", "last_error_hint": "4004 资源包耗尽"},
        }
        dialog._refresh_asr_matrix()
        text = dialog.matrix_state_label.text()
        if not ("电脑声音" in text and "额度不足" in text and "4004" in text):
            fail(failures, f"电脑声音错误提示不真实：{text!r}")

        CURRENT_STATE["value"] = {}
        dialog._refresh_asr_matrix()
        text = dialog.matrix_state_label.text()
        if "读取失败" not in text and "空状态" not in text:
            fail(failures, f"空响应没有当成读取失败：{text!r}")
        if tx2 and (tx2["authorization"].text() != last_auth
                    or tx2["runtime"].text() != last_runtime):
            fail(failures, "空响应覆盖了上一次行状态")
        CURRENT_STATE["value"] = copy.deepcopy(ASR_STATE)
        dialog._refresh_asr_matrix()
        clean_auth = tx2["authorization"].text() if tx2 else ""
        clean_runtime = tx2["runtime"].text() if tx2 else ""
        partial_cases = (
            ({"selfcheck_error": "desktop state read failed"}, ("读取失败",)),
            ({"desktop": {"provider": "tencent",
                          "runtime_error": "device query failed"}}, ("电脑声音", "读取失败")),
            ({"desktop": {"provider": "xunfei",
                          "reason": "11201 licc failed"}}, ("电脑声音", "未授权")),
            ({"desktop": {"provider": "xunfei",
                          "reason": "35001 auth failed"}}, ("电脑声音", "密钥错误")),
            ({"desktop": {"provider": "tencent",
                          "last_error_hint": "4004 资源包耗尽"}}, ("电脑声音", "额度不足")),
            ({"desktop": {"provider": "xunfei",
                          "last_error_hint": "10163 param validate error"}},
             ("电脑声音", "协议不支持")),
        )
        for extra, words in partial_cases:
            state = copy.deepcopy(ASR_STATE)
            state.update(extra)
            CURRENT_STATE["value"] = state
            dialog._refresh_asr_matrix()
            text = dialog.matrix_state_label.text()
            if not all(word in text for word in words):
                fail(failures, f"ok=true 局部失败没有分类 {words}：{text!r}")
            if "已读取" in text:
                fail(failures, f"ok=true 有局部失败仍写已读取：{text!r}")
            if tx2 and (tx2["authorization"].text() != clean_auth
                        or tx2["runtime"].text() != clean_runtime):
                fail(failures, "ok=true 局部失败没有保留正常行状态")
        CURRENT_STATE["value"] = copy.deepcopy(ASR_STATE)
        dialog._refresh_asr_matrix()

        end_key = "desktop.stt_end_window"
        vad_key = "desktop.stt_vad_silence"
        max_key = "desktop.stt_max_speak"
        note = getattr(dialog, "asr_param_note", None)
        if note is None:
            fail(failures, "电脑声音参数区缺少断句说明")
        if dialog._controls[end_key].isHidden():
            fail(failures, "豆包应显示 end_window")
        if not dialog._controls[vad_key].isHidden() or not dialog._controls[max_key].isHidden():
            fail(failures, "豆包不应显示腾讯断句参数")

        desktop_vendor = dialog._controls["desktop.asr_vendor"]
        desktop_vendor.setCurrentIndex(desktop_vendor.findData("tencent"))
        if not dialog._controls[end_key].isHidden():
            fail(failures, "腾讯不应显示豆包 end_window")
        if dialog._controls[vad_key].isHidden() or dialog._controls[max_key].isHidden():
            fail(failures, "腾讯应显示 vad_silence / max_speak")
        if note is not None and not note.isHidden():
            fail(failures, "腾讯有真实参数时不应显示服务端断句说明")

        desktop_vendor.setCurrentIndex(desktop_vendor.findData("xunfei"))
        vendor_items = items(dialog, "desktop.asr_vendor")
        xunfei_item = vendor_items.get("xunfei")
        if xunfei_item is None or not xunfei_item.isEnabled():
            fail(failures, "讯飞 RTASR 已接入，电脑声音厂商不应被禁用")
        desktop_service = items(dialog, "desktop.asr_service")
        if "xf_rtasr_llm" not in desktop_service:
            fail(failures, "电脑声音没有列出讯飞 RTASR")
        elif not desktop_service["xf_rtasr_llm"].isEnabled():
            fail(failures, "已接入的讯飞 RTASR 不可选")
        if "xf_iat_llm_2" in desktop_service and desktop_service["xf_iat_llm_2"].isEnabled():
            fail(failures, "未接入的讯飞服务仍可选")
        service_combo = dialog._controls["desktop.asr_service"]
        service_combo.setCurrentIndex(service_combo.findData("xf_rtasr_llm"))
        if not (
                dialog._controls[end_key].isHidden()
                and dialog._controls[vad_key].isHidden()
                and dialog._controls[max_key].isHidden()):
            fail(failures, "讯飞 RTASR 不应显示豆包/腾讯调节器")
        if note is None or note.isHidden() or "由服务端自动断句" not in note.text():
            fail(failures, "讯飞 RTASR 没有显示「由服务端自动断句」")

        voice_vendor = dialog._controls["voice.asr_vendor"]
        voice_vendor.setCurrentIndex(voice_vendor.findData("xunfei"))
        voice_service = items(dialog, "voice.asr_service")
        if "xf_iat_llm_2" in voice_service and voice_service["xf_iat_llm_2"].isEnabled():
            fail(failures, "麦克风未接入服务仍可选")
        if "xf_rtasr_llm" in voice_service and not voice_service["xf_rtasr_llm"].isEnabled():
            fail(failures, "麦克风已接入 RTASR 不可选")
        voice_vendor.setCurrentIndex(voice_vendor.findData(""))
        astrbot_items = items(dialog, "voice.asr_service")
        if "astrbot-current" not in astrbot_items or not astrbot_items["astrbot-current"].isEnabled():
            fail(failures, "跟随 AstrBot 时提供商被误当成未接入禁用")
        voice_vendor.setCurrentIndex(voice_vendor.findData("xunfei"))

        desktop_vendor.setCurrentIndex(desktop_vendor.findData("doubao"))
        if dialog._controls[end_key].isHidden():
            fail(failures, "切回豆包后 end_window 没有恢复")
        if not (dialog._controls[vad_key].isHidden() and dialog._controls[max_key].isHidden()):
            fail(failures, "切回豆包后腾讯参数没有隐藏")
        if not items(dialog, "desktop.asr_vendor")["xunfei"].isEnabled():
            fail(failures, "切换厂商后禁用状态残留：讯飞仍被禁用")

        voice_vendor.setCurrentIndex(voice_vendor.findData("tencent"))
        voice_service_combo = dialog._controls["voice.asr_service"]
        voice_service_combo.setCurrentIndex(voice_service_combo.findData("tx_stream_1"))
        if str(desktop_vendor.currentData()) != "doubao":
            fail(failures, "改麦克风配置影响了电脑声音厂商")
        if str(dialog._controls["desktop.asr_service"].currentData()) != "auto":
            fail(failures, "改麦克风配置影响了电脑声音服务")

        desktop_vendor.setCurrentIndex(desktop_vendor.findData("tencent"))
        service_combo = dialog._controls["desktop.asr_service"]
        service_combo.setCurrentIndex(service_combo.findData("tx_stream_generic"))
        if str(voice_vendor.currentData()) != "tencent":
            fail(failures, "改电脑声音配置影响了麦克风厂商")
        if str(voice_service_combo.currentData()) != "tx_stream_1":
            fail(failures, "改电脑声音配置影响了麦克风服务")

        if not dialog._save(False):
            fail(failures, "两路配置保存失败")
        fake_post.calls = []
        mode_combo = dialog._controls["voice.asr_mode"]
        mode_combo.setCurrentIndex(mode_combo.findData("file"))
        if not dialog._save(False):
            fail(failures, "识别模式修改后保存失败")
        urls = [url for url, _payload in fake_post.calls]
        if not any(url.endswith("/mic/reload") for url in urls):
            fail(failures, f"麦克风设置保存后没有 /mic/reload：{urls}")
        if any(url.endswith("/desktop/enable") for url in urls):
            fail(failures, f"只改麦克风却重载了电脑声音：{urls}")

        fake_post.calls = []
        desktop_vendor = dialog._controls["desktop.asr_vendor"]
        desktop_vendor.setCurrentIndex(desktop_vendor.findData("doubao"))
        if not dialog._save(False):
            fail(failures, "电脑声音修改后保存失败")
        urls = [url for url, _payload in fake_post.calls]
        if not any(url.endswith("/desktop/enable") for url in urls):
            fail(failures, f"电脑声音设置保存后没有重载：{urls}")
        if any(url.endswith("/mic/reload") for url in urls):
            fail(failures, f"只改电脑声音却重载了麦克风：{urls}")

        voice_vendor = dialog._controls["voice.asr_vendor"]
        voice_vendor.setCurrentIndex(voice_vendor.findData("xunfei"))
        file_services = items(dialog, "voice.asr_service")
        if file_services.get("auto") is not None and file_services["auto"].isEnabled():
            fail(failures, "当前模式没有已接入服务时 auto 仍可选")
        for key in ("xf_file_fast", "xf_file_large"):
            if key in file_services and file_services[key].isEnabled():
                fail(failures, f"未接入的 {key} 仍可选")
        if dialog._save(False):
            fail(failures, "讯飞文件转写没有已接入服务仍能保存")
        if "没有已接入" not in dialog.dirty.text():
            fail(failures, f"无可用服务时没有给人话：{dialog.dirty.text()!r}")
        dialog._set("voice.asr_service", "xf_file_fast")
        if dialog._save(False):
            fail(failures, "未接入的 xf_file_fast 仍能进入生效配置")
        if "未接入" not in dialog.dirty.text():
            fail(failures, f"未接入服务没有给人话：{dialog.dirty.text()!r}")
        voice_vendor.setCurrentIndex(voice_vendor.findData("tencent"))
        if not dialog._save(False):
            fail(failures, "恢复有已接入服务的厂商后保存失败")

        desktop_vendor.setCurrentIndex(desktop_vendor.findData("xunfei"))
        desktop_services = items(dialog, "desktop.asr_service")
        classic = desktop_services.get("xf_iat_classic")
        if classic is not None and classic.isEnabled():
            fail(failures, "电脑声音经典听写不是持续流式却可选")
        dialog._set("desktop.asr_service", "xf_iat_classic")
        if dialog._save(False):
            fail(failures, "电脑声音非持续流式服务仍能保存")
        if "持续流式" not in dialog.dirty.text():
            fail(failures, f"电脑声音非持续流式没有给人话：{dialog.dirty.text()!r}")
        dialog._set("desktop.asr_service", "auto")
        desktop_vendor.setCurrentIndex(desktop_vendor.findData("doubao"))
        if not dialog._save(False):
            fail(failures, "恢复电脑声音有效配置后保存失败")

        if settings.get("voice.asr_mode") != "file":
            fail(failures, "麦克风识别模式没有保存")
        if settings.get("desktop.asr_vendor") != "doubao":
            fail(failures, "电脑声音厂商没有保存")
        if hasattr(dialog, "_asr_state"):
            fail(failures, "设置页仍保存完整 /asr/state 响应")
        state_calls = sum(1 for url in getattr(fake_get, "calls", [])
                          if url.endswith("/asr/state"))
        dialog._mark_closed()
        dialog._refresh_asr_matrix()
        if sum(1 for url in getattr(fake_get, "calls", [])
               if url.endswith("/asr/state")) != state_calls:
            fail(failures, "关闭设置窗后仍发起了 /asr/state 刷新")
        dialog.deleteLater()
        app.processEvents()

        settings.set("desktop.asr_vendor", "xunfei")
        settings.set("desktop.asr_service", "xf_iat_classic")
        old = console_settings.SettingsDialog(Host())
        old.show()
        app.processEvents()
        old_combo = old._controls["desktop.asr_service"]
        if str(old_combo.currentData()) != "auto":
            fail(failures, f"旧配置校正后界面不是 auto：{old_combo.currentData()!r}")
        if str(old.session.get("desktop.asr_service")) != "auto":
            fail(failures, "旧配置校正值没有进入 pending")
        if "项未保存" not in old.dirty.text():
            fail(failures, f"旧配置校正没有提示 dirty：{old.dirty.text()!r}")
        if "校正" not in old.dirty.text():
            fail(failures, f"旧配置校正提示不清楚：{old.dirty.text()!r}")
        old.session.set("voice.gain", 2.6)
        if not old._save(False):
            fail(failures, "校正旧配置后保存无关项失败")
        if settings.get("desktop.asr_service") != "auto":
            fail(failures, "保存后实际配置仍是旧值，界面却显示 auto")
        if str(old_combo.currentData()) != "auto":
            fail(failures, "保存后界面与校正值不一致")
        old.deleteLater()
        app.processEvents()

        settings.set("voice.asr_vendor", "xunfei")
        settings.set("voice.asr_mode", "file")
        settings.set("voice.asr_service", "auto")
        bad = console_settings.SettingsDialog(Host())
        bad.show()
        app.processEvents()
        bad.session.set("voice.gain", 2.7)
        if bad._save(False):
            fail(failures, "旧配置当前模式无可用服务仍能保存")
        if "没有已接入" not in bad.dirty.text():
            fail(failures, f"旧配置无可用服务没有走 asr_route_error：{bad.dirty.text()!r}")
        bad.deleteLater()
        app.processEvents()
        settings.set("voice.asr_mode", "stream")
        settings.set("voice.asr_vendor", "xunfei")
        settings.set("voice.asr_service", "auto")
        settings.set("desktop.asr_vendor", "doubao")
        settings.set("desktop.asr_service", "auto")

        CURRENT_STATE["value"] = {
            "ok": True,
            "authorization": {
                "tx_stream_2": "已授权",
                "tx_stream_1": "额度不足",
                "tx_stream_generic": "未授权",
                "xf_rtasr_llm": "协议不支持",
                "xf_iat_classic": "未授权",
                "xf_iat_llm_2": "未授权",
            },
        }
        settings.set("voice.asr_vendor", "tencent")
        settings.set("voice.asr_mode", "stream")
        settings.set("voice.asr_service", "auto")
        settings.set("desktop.asr_vendor", "xunfei")
        settings.set("desktop.asr_service", "auto")
        titles = console_settings.SettingsDialog(Host())
        titles.show()
        app.processEvents()
        voice_combo = titles._controls["voice.asr_service"]
        desktop_combo = titles._controls["desktop.asr_service"]
        tx2 = combo_entry(voice_combo, "tx_stream_2")
        tx1 = combo_entry(voice_combo, "tx_stream_1")
        txg = combo_entry(voice_combo, "tx_stream_generic")
        rtasr = combo_entry(desktop_combo, "xf_rtasr_llm")
        classic = combo_entry(desktop_combo, "xf_iat_classic")
        xf2 = combo_entry(desktop_combo, "xf_iat_llm_2")
        if not tx2 or "已授权" in tx2[1] or "未检测" in tx2[1] or not tx2[2]:
            fail(failures, f"已授权不应追加异常标签：{tx2}")
        undetected_title = console_settings.service_choice_title(
            asr_matrix.capability("tx_stream_2"), False, "未检测")
        if "（" in undetected_title:
            fail(failures, f"未检测不应追加异常标签：{undetected_title!r}")
        key_title = console_settings.service_choice_title(
            asr_matrix.capability("tx_stream_2"), False, "密钥错误")
        if "（密钥错误）" not in key_title:
            fail(failures, f"密钥错误没有追加标签：{key_title!r}")
        if not tx1 or "（额度不足）" not in tx1[1] or not tx1[2]:
            fail(failures, f"额度不足标签/可选状态错误：{tx1}")
        if not txg or "（未授权）" not in txg[1] or not txg[2]:
            fail(failures, f"未授权标签/可选状态错误：{txg}")
        if not rtasr or "（协议不支持）" not in rtasr[1] or not rtasr[2]:
            fail(failures, f"讯飞 RTASR 标签/可选状态错误：{rtasr}")
        if not classic or "（仅整段）" not in classic[1] or classic[2]:
            fail(failures, f"桌面 classic 应仅整段且禁用：{classic}")
        if classic and ("未接入" in classic[1] or "未授权" in classic[1]):
            fail(failures, f"仅整段优先级错误：{classic[1]!r}")
        if not xf2 or "（未接入）" not in xf2[1] or xf2[2]:
            fail(failures, f"未接入标签/禁用状态错误：{xf2}")
        if xf2 and "未授权" in xf2[1]:
            fail(failures, f"未接入优先级错误：{xf2[1]!r}")

        idx = voice_combo.findData("tx_stream_1")
        voice_combo.setCurrentIndex(idx)
        pending_before = dict(titles.session.pending)
        count_before = voice_combo.count()
        current_before = voice_combo.currentData()
        index_before = voice_combo.currentIndex()
        inserted, removed, changed = [], [], []
        voice_combo.model().rowsInserted.connect(lambda *args: inserted.append(1))
        voice_combo.model().rowsRemoved.connect(lambda *args: removed.append(1))
        voice_combo.currentIndexChanged.connect(lambda *args: changed.append(1))
        voice_combo.showPopup()
        app.processEvents()
        popup_before = voice_combo.view().isVisible()
        CURRENT_STATE["value"]["authorization"]["tx_stream_1"] = "未授权"
        titles._refresh_asr_matrix()
        updated = combo_entry(voice_combo, "tx_stream_1")
        if not updated or "（未授权）" not in updated[1]:
            fail(failures, f"refresh 没有在原 item 上更新账号状态：{updated}")
        if (voice_combo.count() != count_before
                or voice_combo.currentData() != current_before
                or voice_combo.currentIndex() != index_before):
            fail(failures, "refresh 改变了下拉项或当前选项")
        if inserted or removed or changed:
            fail(failures, f"refresh 重建了下拉：insert={len(inserted)} remove={len(removed)} changed={len(changed)}")
        if titles.session.pending != pending_before:
            fail(failures, "refresh 改变了 pending")
        if popup_before and not voice_combo.view().isVisible():
            fail(failures, "refresh 关闭了下拉弹层")
        voice_combo.hidePopup()
        titles.deleteLater()
        app.processEvents()
        CURRENT_STATE["value"] = copy.deepcopy(ASR_STATE)
        settings.set("voice.asr_vendor", "xunfei")
        settings.set("voice.asr_mode", "stream")
        settings.set("voice.asr_service", "auto")
        settings.set("desktop.asr_vendor", "doubao")
        settings.set("desktop.asr_service", "auto")

        late = console_settings.SettingsDialog(Host())
        late.show()
        app.processEvents()
        captured = {}
        real_run = late.host._run_bg
        late.host._run_bg = lambda fn, done: captured.update(done=done)
        late._refresh_asr_matrix()
        if "done" not in captured:
            fail(failures, "没有捕获到 asr 后台回调")
        late.host._run_bg = real_run
        late._mark_closed()
        late.deleteLater()
        app.processEvents()
        try:
            captured["done"]({}, None)
        except Exception as error:  # noqa: BLE001 - 测的就是回调不能碰已销毁控件
            fail(failures, f"关闭后的 asr 后台回调访问了已销毁控件：{error}")

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("能力矩阵测试通过：真实状态 / 密钥只显名称 / 参数显隐 / 两路独立 / 保存重载")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
