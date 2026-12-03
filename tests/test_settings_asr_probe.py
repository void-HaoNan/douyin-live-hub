"""识别服务下拉展开探测：实时状态、统一禁用、保存拦截（离线）。

只开离屏窗口、只打假接口，不联网、不写真实配置：
- 展开麦克风/电脑声音服务下拉时通过 host._run_bg 异步 POST /asr/probe；
- 探测中选项暂时禁用，结果回来后 setItemText/setEnabled 原地更新；
- 未接入/仅整段始终禁用，未开通/密钥错误/额度不足按真实结果禁用；
- auto 只在至少一个服务 allowed 时可选；
- 当前已选但新检测不可用时不静默改选，保存给出人话并阻断；
- 失败/空响应保留上次状态并明确提示，关闭窗口后回调不碰控件；
- 厂商下拉展开时后台并发探测讯飞/豆包/腾讯，按服务 allowed 汇总厂商状态；
- 厂商与具体服务共用同一份结果，空 vendor 跟随 AstrBot 且保持可选。
"""
from __future__ import annotations

import copy
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtWidgets import QApplication, QLabel, QWidget

import console_helpers
import console_settings
import console_wizard
from lib import asr_matrix, settings, setup_check

SECRET = "sk-probe-must-never-be-kept-0123456789"

TENCENT_OK = {
    "ok": True,
    "checked_at": 1700000000.0,
    "authorization": {"tx_stream_2": "已开通", "tx_stream_1": "未开通"},
    "results": {
        "tx_stream_2": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "tx_stream_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                        "message": "not subscribed"},
        "tx_stream_generic": {"allowed": False, "status": "密钥错误", "kind": "credentials",
                              "message": "bad key " + SECRET},
    },
    "api_key": SECRET,
    "raw": {"results": SECRET},
}

TENCENT_FLIP = {
    "ok": True,
    "checked_at": 1700000001.0,
    "results": {
        "tx_stream_2": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                        "message": ""},
        "tx_stream_1": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "tx_stream_generic": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                              "message": ""},
    },
}

TENCENT_DENIED = {
    "ok": True,
    "checked_at": 1700000002.0,
    "results": {
        "tx_stream_2": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                        "message": ""},
        "tx_stream_1": {"allowed": False, "status": "密钥错误", "kind": "credentials",
                        "message": ""},
        "tx_stream_generic": {"allowed": False, "status": "额度不足", "kind": "quota",
                              "message": ""},
    },
}

TENCENT_CONNECTION_FAILED = {
    "ok": True,
    "checked_at": 1700000005.0,
    "results": {
        "tx_stream_2": {"allowed": True, "status": "连接失败", "kind": "network",
                        "message": "timeout"},
        "tx_stream_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                        "message": ""},
        "tx_stream_generic": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                              "message": ""},
    },
}

TENCENT_PROTOCOL = {
    "ok": True,
    "checked_at": 1700000006.0,
    "results": {
        "tx_stream_2": {"allowed": False, "status": "协议不支持", "kind": "protocol",
                        "message": ""},
        "tx_stream_1": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "tx_stream_generic": {"allowed": False, "status": "额度不足", "kind": "quota",
                              "message": ""},
    },
}

XUNFEI_DESKTOP = {
    "ok": True,
    "checked_at": 1700000003.0,
    "results": {
        "xf_rtasr_llm": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "xf_iat_classic": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "xf_iat_llm_2": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "xf_iat_llm_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_multi": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                             "message": ""},
        "xf_iat_llm_dialect": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                               "message": ""},
    },
}

XUNFEI_WIZARD = {
    "ok": True,
    "checked_at": 1700000004.0,
    "results": {
        "xf_rtasr_llm": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_classic": {"allowed": True, "status": "已开通", "kind": "ok", "message": ""},
        "xf_iat_llm_2": {"allowed": False, "status": "未接入", "kind": "protocol",
                         "message": ""},
        "xf_iat_llm_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_multi": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                             "message": ""},
        "xf_iat_llm_dialect": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                               "message": ""},
    },
}

XUNFEI_VENDOR_DENIED = {
    "ok": True,
    "checked_at": 1700000010.0,
    "results": {
        "xf_rtasr_llm": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_2": {"allowed": False, "status": "未接入", "kind": "not_wired",
                         "message": ""},
        "xf_iat_llm_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_multi": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                             "message": ""},
        "xf_iat_llm_dialect": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                               "message": ""},
        "xf_iat_classic": {"allowed": False, "status": "额度不足", "kind": "quota",
                           "message": ""},
    },
    "api_key": SECRET,
}

XUNFEI_VENDOR_RESTORED = {
    "ok": True,
    "checked_at": 1700000011.0,
    "results": {
        "xf_rtasr_llm": {"allowed": True, "status": "已开通", "kind": "granted",
                         "message": "ok"},
        "xf_iat_llm_2": {"allowed": False, "status": "未接入", "kind": "not_wired",
                         "message": ""},
        "xf_iat_llm_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_multi": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                             "message": ""},
        "xf_iat_llm_dialect": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                               "message": ""},
        "xf_iat_classic": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                           "message": ""},
    },
}

XUNFEI_VENDOR_NETWORK = {
    "ok": True,
    "checked_at": 1700000012.0,
    "results": {
        "xf_rtasr_llm": {"allowed": True, "status": "连接失败", "kind": "network",
                         "message": "timeout"},
        "xf_iat_llm_2": {"allowed": False, "status": "未接入", "kind": "not_wired",
                         "message": ""},
        "xf_iat_llm_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_multi": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                             "message": ""},
        "xf_iat_llm_dialect": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                               "message": ""},
        "xf_iat_classic": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                           "message": ""},
    },
}

XUNFEI_DESKTOP_CLASSIC_ONLY = {
    "ok": True,
    "checked_at": 1700000013.0,
    "results": {
        "xf_rtasr_llm": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_2": {"allowed": False, "status": "未接入", "kind": "not_wired",
                         "message": ""},
        "xf_iat_llm_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                         "message": ""},
        "xf_iat_llm_multi": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                             "message": ""},
        "xf_iat_llm_dialect": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                               "message": ""},
        # 协议实际不会给持续流式返回这个，用合成响应验证厂商汇总不能把仅整段算成可用。
        "xf_iat_classic": {"allowed": True, "status": "已开通", "kind": "granted",
                           "message": ""},
    },
}

DOUBAO_VENDOR_DENIED = {
    "ok": True,
    "checked_at": 1700000014.0,
    "results": {
        "db_stream": {"allowed": False, "status": "额度不足", "kind": "quota",
                      "message": ""},
    },
}

TENCENT_VENDOR_GENERIC = {
    "ok": True,
    "checked_at": 1700000015.0,
    "results": {
        "tx_stream_2": {"allowed": False, "status": "额度不足", "kind": "quota",
                        "message": ""},
        "tx_stream_1": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                        "message": ""},
        "tx_stream_generic": {"allowed": True, "status": "已开通", "kind": "granted",
                              "message": "generic ok " + SECRET},
    },
    "raw": {"api_key": SECRET},
}

TENCENT_VENDOR_DENIED = {
    "ok": True,
    "checked_at": 1700000016.0,
    "results": {
        "tx_stream_2": {"allowed": False, "status": "未开通", "kind": "unauthorized",
                        "message": ""},
        "tx_stream_1": {"allowed": False, "status": "密钥错误", "kind": "credentials",
                        "message": ""},
        "tx_stream_generic": {"allowed": False, "status": "额度不足", "kind": "quota",
                              "message": ""},
    },
}

ASR_STATE = {"ok": True, "authorization": {}}


class Backend:
    def __init__(self):
        self.probe = copy.deepcopy(TENCENT_OK)
        self.raise_probe = False
        self.vendor_mode = False
        self.vendor_responses = {}
        self.vendor_raise = set()
        self.vendor_barrier = None
        self.vendor_threads = []
        self.vendor_starts = {}
        self.vendor_ends = {}
        self.barrier_broken = False
        self.posts = []
        self.gets = []
        self._lock = threading.Lock()

    def post(self, url, payload=None, **_kwargs):
        self.posts.append((url, copy.deepcopy(payload)))
        if url.endswith("/asr/probe"):
            if self.vendor_mode:
                return self._vendor_post(str((payload or {}).get("vendor") or ""))
            if self.raise_probe:
                raise RuntimeError("probe-down")
            return copy.deepcopy(self.probe)
        return {"ok": True}

    def _vendor_post(self, vendor):
        with self._lock:
            self.vendor_threads.append((vendor, threading.current_thread().name))
            self.vendor_starts[vendor] = time.perf_counter()
        try:
            if self.vendor_barrier is not None:
                try:
                    self.vendor_barrier.wait(timeout=2.0)
                except threading.BrokenBarrierError:
                    self.barrier_broken = True
            if vendor in self.vendor_raise:
                raise RuntimeError(f"{vendor}-probe-down")
            return copy.deepcopy(self.vendor_responses.get(vendor) or {})
        finally:
            with self._lock:
                self.vendor_ends[vendor] = time.perf_counter()

    def get(self, url, **_kwargs):
        self.gets.append(url)
        if url.endswith("/asr/state"):
            return copy.deepcopy(ASR_STATE)
        if url.endswith("/live/source"):
            return {"mode": "douyin", "douyin_room": "123", "bilibili_room": ""}
        if url.endswith("/capture/state"):
            return {"captures": {"douyin": {"alive": True, "pid": 1}}}
        return {}

    def probe_posts(self):
        return [(url, payload) for url, payload in self.posts
                if url.endswith("/asr/probe")]

    def reset_vendor_marks(self):
        with self._lock:
            self.vendor_threads = []
            self.vendor_starts = {}
            self.vendor_ends = {}
            self.barrier_broken = False


class Host(QWidget):
    """把 _run_bg 排成队列，测试里显式 drain，证明界面线程没有同步等。"""

    def __init__(self):
        super().__init__()
        self.widget = self
        self.status = QLabel()
        self.jobs = []
        self.switches = []
        self.float_calls = []

    def _run_bg(self, fn, done):
        self.jobs.append((fn, done))

    def drain(self):
        jobs, self.jobs = self.jobs, []
        for fn, done in jobs:
            try:
                result, error = fn(), None
            except Exception as exc:  # noqa: BLE001 - 和后台上落通道保持一致
                result, error = None, exc
            done(result, error)
        return len(jobs)

    def _asr_service_choices(self, vendor="", mode="", authorization=None):
        vendor = str(vendor or "")
        if not vendor:
            return [("auto", "自动"), ("astrbot-current", "AstrBot 当前识别")]
        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, False, auth.get(item["key"])))
            for item in asr_matrix.services(vendor, str(mode or "stream"))]

    def _desktop_service_choices(self, vendor="", authorization=None):
        auth = authorization if isinstance(authorization, dict) else {}
        return [("auto", "自动（按优先级）")] + [
            (item["key"], console_settings.service_choice_title(
                item, True, auth.get(item["key"])))
            for item in asr_matrix.services(str(vendor or "doubao"), "stream")]

    def set_mic_enabled(self, on):
        self.switches.append(("mic", bool(on)))

    def set_reply_voice(self, on):
        self.switches.append(("reply", bool(on)))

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


def reset_settings(tmp):
    settings.DATA_DIR = tmp
    settings.FILE = os.path.join(tmp, "settings.json")
    settings._LOCK_FILE = settings.FILE + ".lock"
    settings._cache["mtime"] = None
    settings._cache["data"] = {}
    console_helpers.CONSOLE_LOG = os.path.join(tmp, "console.log")


def service_entry(combo, key):
    index = combo.findData(key)
    if index < 0:
        return None
    return index, combo.itemText(index), combo.model().item(index).isEnabled()


def all_items(combo):
    return [combo.model().item(index).isEnabled() for index in range(combo.count())]


def check(failures, name, ok, detail=""):
    print(("  [通过] " if ok else "  [失败] ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        failures.append(f"{name} → {detail}")


def make_dialog(host, app):
    dialog = console_settings.SettingsDialog(host)
    dialog.show()
    app.processEvents()
    host.drain()
    app.processEvents()
    return dialog


def begin_vendor_probe(combo, backend, host, app, responses,
                       raise_vendors=(), barrier=True):
    backend.vendor_mode = True
    backend.vendor_responses = copy.deepcopy(responses)
    backend.vendor_raise = set(raise_vendors)
    backend.vendor_barrier = threading.Barrier(3) if barrier else None
    backend.reset_vendor_marks()
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    return {"jobs": len(host.jobs), "posts": backend.probe_posts()}


def finish_vendor_probe(host, app, backend, combo=None):
    host.drain()
    app.processEvents()
    posts = backend.probe_posts()
    if combo is not None:
        combo.hidePopup()
    return posts


def vendor_payloads(posts):
    return {str(payload.get("vendor") or ""): payload for _url, payload in posts}


def test_settings(app, tmp, failures):
    reset_settings(tmp)
    settings.set("voice.asr_vendor", "tencent")
    settings.set("voice.asr_mode", "stream")
    settings.set("voice.asr_service", "auto")
    settings.set("desktop.asr_vendor", "xunfei")
    settings.set("desktop.asr_service", "auto")
    settings.set("llm.api_key", SECRET)
    blocked = console_settings.parse_probe_results(
        {"results": {"tx_stream_2": {"allowed": True, "status": "未开通",
                                     "message": SECRET}}}, ["tx_stream_2"])
    check(failures, "未开通状态即使 allowed=true 也不得放行",
          blocked.get("tx_stream_2") == {"allowed": False, "status": "未开通"},
          blocked)

    backend = Backend()
    console_settings.post_json = backend.post
    console_settings.get_json = backend.get
    host = Host()
    dialog = make_dialog(host, app)
    combo = dialog._controls["voice.asr_service"]
    service_combo_type = getattr(console_settings, "ServiceCombo", None)
    check(failures, "设置页服务下拉走统一展开钩子",
          service_combo_type is not None and isinstance(combo, service_combo_type),
          type(combo).__name__)

    combo.setCurrentIndex(combo.findData("tx_stream_2"))
    pending_before = dict(dialog.session.pending)
    count_before = combo.count()
    index_before = combo.currentIndex()
    data_before = combo.currentData()
    inserted, removed, changed = [], [], []
    combo.model().rowsInserted.connect(lambda *args: inserted.append(1))
    combo.model().rowsRemoved.connect(lambda *args: removed.append(1))
    combo.currentIndexChanged.connect(lambda *args: changed.append(1))

    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    check(failures, "展开只排一个探测后台任务", len(host.jobs) == 1, len(host.jobs))
    check(failures, "展开时没有在 GUI 线程同步打接口",
          not backend.probe_posts(), backend.probe_posts())
    check(failures, "探测期间所有服务选项暂时禁用",
          all_items(combo) and not any(all_items(combo)), all_items(combo))
    check(failures, "探测期间弹层保持展开", combo.view().isVisible(),
          combo.view().isVisible())
    check(failures, "探测期间当前选项没有被改选",
          combo.currentIndex() == index_before and combo.currentData() == data_before,
          (combo.currentIndex(), combo.currentData()))
    check(failures, "探测期间 pending 没有被改动",
          dialog.session.pending == pending_before, dialog.session.pending)

    combo.showPopup()
    app.processEvents()
    check(failures, "重复展开不重复打飞请求", len(host.jobs) == 1, len(host.jobs))

    host.drain()
    app.processEvents()
    probe_posts = backend.probe_posts()
    check(failures, "探测请求带当前 vendor/mode/services/require_continuous",
          len(probe_posts) == 1
          and probe_posts[0][1] == {"vendor": "tencent", "mode": "stream",
                                    "services": ["tx_stream_2", "tx_stream_1",
                                                 "tx_stream_generic"],
                                    "require_continuous": False},
          probe_posts)
    tx2 = service_entry(combo, "tx_stream_2")
    tx1 = service_entry(combo, "tx_stream_1")
    txg = service_entry(combo, "tx_stream_generic")
    auto = service_entry(combo, "auto")
    check(failures, "已开通服务可选且标题追加 realtime status",
          tx2 is not None and tx2[2] and "（已开通）" in tx2[1], tx2)
    check(failures, "未开通服务禁用且与未接入区分",
          tx1 is not None and not tx1[2] and "（未开通）" in tx1[1]
          and "未接入" not in tx1[1], tx1)
    check(failures, "密钥错误服务禁用",
          txg is not None and not txg[2] and "（密钥错误）" in txg[1], txg)
    check(failures, "至少一个服务 allowed 时 auto 可选",
          auto is not None and auto[2], auto)
    check(failures, "结果回来没有重建下拉或改选",
          not inserted and not removed and not changed
          and combo.count() == count_before
          and combo.currentIndex() == index_before
          and combo.currentData() == data_before,
          (len(inserted), len(removed), len(changed), combo.count(),
           combo.currentIndex(), combo.currentData()))
    check(failures, "结果回来 pending 未被改动",
          dialog.session.pending == pending_before, dialog.session.pending)
    check(failures, "结果回来弹层仍保持展开", combo.view().isVisible(),
          combo.view().isVisible())
    stored = (getattr(dialog, "_asr_probe", {}) or {}).get("voice.asr_service") or {}
    check(failures, "只保存 allowed/status，不保存密钥或完整响应",
          stored and all(set(row) <= {"allowed", "status"} for row in stored.values())
          and SECRET not in repr(stored), stored)
    check(failures, "探测结果不写入完整响应属性",
          not hasattr(dialog, "_asr_probe_response"), dir(dialog))
    combo_text = " ".join(combo.itemText(index) for index in range(combo.count()))
    check(failures, "服务标题不显示密钥或原始消息",
          SECRET not in combo_text, combo_text)
    combo.hidePopup()

    backend.probe = copy.deepcopy(TENCENT_FLIP)
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    check(failures, "第二次展开重新检测", len(host.jobs) == 1, len(host.jobs))
    host.drain()
    app.processEvents()
    tx2 = service_entry(combo, "tx_stream_2")
    tx1 = service_entry(combo, "tx_stream_1")
    check(failures, "后台开通 allowed false→true 恢复可选",
          tx1 is not None and tx1[2] and "（已开通）" in tx1[1], tx1)
    check(failures, "账号不可用 allowed true→false 禁用",
          tx2 is not None and not tx2[2] and "（未开通）" in tx2[1], tx2)
    check(failures, "新检测不可用时不静默改选",
          combo.currentData() == "tx_stream_2", combo.currentData())
    check(failures, "当前已选不可用时保存被拦截", not dialog._save(False),
          "save returned True")
    check(failures, "保存拦截给出未开通人话",
          "未开通" in dialog.dirty.text() and "大模型 2.0" in dialog.dirty.text(),
          dialog.dirty.text())
    check(failures, "保存拦截没有写入生效配置",
          settings.get("voice.asr_service") == "auto",
          settings.get("voice.asr_service"))
    combo.hidePopup()

    combo.setCurrentIndex(combo.findData("auto"))
    backend.probe = copy.deepcopy(TENCENT_DENIED)
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    auto = service_entry(combo, "auto")
    denied_tx1 = service_entry(combo, "tx_stream_1")
    denied_txg = service_entry(combo, "tx_stream_generic")
    check(failures, "密钥错误服务按真实状态禁用",
          denied_tx1 is not None and not denied_tx1[2]
          and "（密钥错误）" in denied_tx1[1], denied_tx1)
    check(failures, "额度不足服务按真实状态禁用",
          denied_txg is not None and not denied_txg[2]
          and "（额度不足）" in denied_txg[1], denied_txg)
    check(failures, "没有服务 allowed 时 auto 禁用",
          auto is not None and not auto[2], auto)
    check(failures, "auto 不可用时不静默改选", combo.currentData() == "auto",
          combo.currentData())
    check(failures, "auto 不可用时保存被拦截", not dialog._save(False),
          "save returned True")
    check(failures, "auto 拦截给出已开通人话",
          "自动" in dialog.dirty.text() and "已开通" in dialog.dirty.text(),
          dialog.dirty.text())
    combo.hidePopup()

    backend.probe = copy.deepcopy(TENCENT_PROTOCOL)
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    protocol = service_entry(combo, "tx_stream_2")
    protocol_ok = service_entry(combo, "tx_stream_1")
    protocol_quota = service_entry(combo, "tx_stream_generic")
    check(failures, "协议不支持按真实状态禁用",
          protocol is not None and not protocol[2]
          and "（协议不支持）" in protocol[1], protocol)
    check(failures, "同一响应里已开通服务恢复可选",
          protocol_ok is not None and protocol_ok[2]
          and "（已开通）" in protocol_ok[1], protocol_ok)
    check(failures, "同一响应里的额度不足仍禁用",
          protocol_quota is not None and not protocol_quota[2]
          and "（额度不足）" in protocol_quota[1], protocol_quota)
    combo.setCurrentIndex(combo.findData("tx_stream_2"))
    check(failures, "协议不支持保存被拦截", not dialog._save(False),
          "save returned True")
    check(failures, "协议不支持保存提示可读",
          "协议不支持" in dialog.dirty.text(), dialog.dirty.text())
    combo.hidePopup()

    backend.probe = copy.deepcopy(TENCENT_CONNECTION_FAILED)
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    failed = service_entry(combo, "tx_stream_2")
    failed_auto = service_entry(combo, "auto")
    failed_error = console_settings.probe_route_error(
        "麦克风识别", "tencent", "stream", "tx_stream_2", False,
        (getattr(dialog, "_asr_probe", {}) or {}).get("voice.asr_service"))
    check(failures, "连接失败不写成已开通",
          failed is not None and "（连接失败）" in failed[1]
          and "已开通" not in failed[1], failed)
    check(failures, "连接失败 allowed=true 时保留重试入口",
          failed is not None and failed[2], failed)
    check(failures, "连接失败时至少一个服务 allowed，auto 仍可选",
          failed_auto is not None and failed_auto[2], failed_auto)
    check(failures, "连接失败不算探测判定的不可保存", not failed_error,
          failed_error)
    combo.hidePopup()

    backend.probe = copy.deepcopy(TENCENT_OK)
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    recovered = service_entry(combo, "tx_stream_2")
    check(failures, "连接失败后再次探测可恢复可选",
          recovered is not None and recovered[2]
          and "（已开通）" in recovered[1], recovered)
    combo.hidePopup()

    backend.raise_probe = True
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    tx2 = service_entry(combo, "tx_stream_2")
    check(failures, "探测失败保留上次可选项与标题",
          tx2 is not None and tx2[2] and "（已开通）" in tx2[1], tx2)
    check(failures, "探测失败明确提示不代表当前可用",
          "探测失败" in dialog.dirty.text() and "上次" in dialog.dirty.text()
          and "不代表当前" in dialog.dirty.text(), dialog.dirty.text())
    combo.hidePopup()

    backend.raise_probe = False
    backend.probe = {"ok": False, "reason": "probe rejected by hub"}
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    tx2 = service_entry(combo, "tx_stream_2")
    check(failures, "探测返回 ok=false 保留上次可选项",
          tx2 is not None and tx2[2] and "（已开通）" in tx2[1], tx2)
    check(failures, "探测返回 ok=false 带出真实原因",
          "probe rejected by hub" in dialog.dirty.text(), dialog.dirty.text())
    combo.hidePopup()

    backend.probe = {}
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    tx2 = service_entry(combo, "tx_stream_2")
    check(failures, "空响应保留上次可选项与标题",
          tx2 is not None and tx2[2] and "（已开通）" in tx2[1], tx2)
    check(failures, "空响应明确提示保留上次",
          "空结果" in dialog.dirty.text() and "上次" in dialog.dirty.text(),
          dialog.dirty.text())
    combo.hidePopup()

    desktop_vendor = dialog._controls["desktop.asr_vendor"]
    desktop_vendor.setCurrentIndex(desktop_vendor.findData("xunfei"))
    desktop_combo = dialog._controls["desktop.asr_service"]
    backend.probe = copy.deepcopy(XUNFEI_DESKTOP)
    backend.posts.clear()
    host.jobs.clear()
    desktop_combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    desktop_probe = backend.probe_posts()
    check(failures, "电脑声音探测传 require_continuous=True",
          len(desktop_probe) == 1
          and desktop_probe[0][1].get("require_continuous") is True,
          desktop_probe)
    rtasr = service_entry(desktop_combo, "xf_rtasr_llm")
    classic = service_entry(desktop_combo, "xf_iat_classic")
    llm2 = service_entry(desktop_combo, "xf_iat_llm_2")
    check(failures, "电脑声音 RTASR 按 allowed 可选",
          rtasr is not None and rtasr[2] and "（已开通）" in rtasr[1], rtasr)
    check(failures, "桌面 classic 即使 allowed 也只标仅整段并禁用",
          classic is not None and not classic[2] and "（仅整段）" in classic[1]
          and "已开通" not in classic[1], classic)
    check(failures, "未接入始终禁用且不冒充已开通",
          llm2 is not None and not llm2[2] and "（未接入）" in llm2[1]
          and "已开通" not in llm2[1], llm2)
    desktop_combo.setCurrentIndex(desktop_combo.findData("xf_iat_classic"))
    check(failures, "桌面 classic 不能保存生效", not dialog._save(False),
          "save returned True")
    check(failures, "桌面 classic 保存拦截说明持续流式",
          "持续流式" in dialog.dirty.text() or "仅整段" in dialog.dirty.text(),
          dialog.dirty.text())
    desktop_combo.hidePopup()

    backend.probe = copy.deepcopy(TENCENT_DENIED)
    backend.posts.clear()
    host.jobs.clear()
    combo.showPopup()
    app.processEvents()
    before = copy.deepcopy(getattr(dialog, "_asr_probe", {}))
    dialog._allow_close = True
    dialog.reject()
    check(failures, "取消关闭设置窗也会停止识别回调", dialog._closed,
          dialog._closed)
    try:
        host.drain()
        app.processEvents()
    except Exception as error:  # noqa: BLE001 - 关闭后回调必须完全静默
        failures.append(f"关闭设置窗后的探测回调抛了异常：{error}")
    check(failures, "关闭设置窗后探测回调不改状态",
          getattr(dialog, "_asr_probe", None) == before,
          getattr(dialog, "_asr_probe", None))
    dialog.deleteLater()
    app.processEvents()

    return host, backend


def test_vendor_probe_voice(app, tmp, failures):
    reset_settings(tmp)
    settings.set("voice.asr_vendor", "tencent")
    settings.set("voice.asr_mode", "stream")
    settings.set("voice.asr_service", "auto")
    settings.set("desktop.asr_vendor", "doubao")
    settings.set("desktop.asr_service", "auto")
    backend = Backend()
    console_settings.post_json = backend.post
    console_settings.get_json = backend.get
    host = Host()
    dialog = make_dialog(host, app)
    vendor_combo = dialog._controls["voice.asr_vendor"]
    service_combo = dialog._controls["voice.asr_service"]
    combo_type = getattr(console_settings, "ServiceCombo", None)
    check(failures, "麦克风厂商下拉也走展开钩子",
          combo_type is not None and isinstance(vendor_combo, combo_type),
          type(vendor_combo).__name__)

    pending_before = dict(dialog.session.pending)
    count_before = vendor_combo.count()
    index_before = vendor_combo.currentIndex()
    data_before = vendor_combo.currentData()
    changed = []
    vendor_combo.currentIndexChanged.connect(lambda *args: changed.append(1))
    responses = {"xunfei": XUNFEI_VENDOR_DENIED,
                 "doubao": DOUBAO_VENDOR_DENIED,
                 "tencent": TENCENT_VENDOR_GENERIC}
    begun = begin_vendor_probe(vendor_combo, backend, host, app, responses)
    check(failures, "厂商展开只排一个后台聚合任务", begun["jobs"] == 1,
          begun["jobs"])
    check(failures, "厂商展开不在 GUI 线程同步请求", not begun["posts"],
          begun["posts"])
    matrix_items = {value: service_entry(vendor_combo, value)
                    for value in ("xunfei", "doubao", "tencent")}
    check(failures, "厂商探测期间三个矩阵厂商都禁用",
          all(item is not None and not item[2] for item in matrix_items.values()),
          matrix_items)
    empty_item = service_entry(vendor_combo, "")
    check(failures, "厂商探测期间跟随 AstrBot 仍可选",
          empty_item is not None and empty_item[2], empty_item)
    check(failures, "厂商探测期间弹层保持展开", vendor_combo.view().isVisible(),
          vendor_combo.view().isVisible())
    check(failures, "厂商探测期间当前厂商和 pending 不变",
          vendor_combo.currentIndex() == index_before
          and vendor_combo.currentData() == data_before
          and dialog.session.pending == pending_before,
          (vendor_combo.currentIndex(), vendor_combo.currentData(),
           dialog.session.pending))
    vendor_combo.showPopup()
    app.processEvents()
    check(failures, "厂商重复展开不重复打飞请求", len(host.jobs) == 1,
          len(host.jobs))

    posts = finish_vendor_probe(host, app, backend)
    check(failures, "厂商展开并发打三次 /asr/probe", len(posts) == 3, posts)
    payloads = vendor_payloads(posts)
    for vendor in ("xunfei", "doubao", "tencent"):
        payload = payloads.get(vendor) or {}
        check(failures, f"厂商探测 {vendor} 参数正确",
              payload.get("vendor") == vendor
              and payload.get("mode") == "stream"
              and payload.get("services") == asr_matrix.chain(vendor, "stream", "auto")
              and payload.get("require_continuous") is False,
              payload)
    check(failures, "三次厂商探测真的并发（barrier 没破）", not backend.barrier_broken,
          backend.vendor_threads)
    if backend.vendor_starts and backend.vendor_ends:
        overlap = max(backend.vendor_starts.values()) < min(backend.vendor_ends.values())
    else:
        overlap = False
    check(failures, "三次厂商探测时间重叠，不是串行", overlap,
          (backend.vendor_starts, backend.vendor_ends))

    xf = service_entry(vendor_combo, "xunfei")
    db = service_entry(vendor_combo, "doubao")
    tx = service_entry(vendor_combo, "tencent")
    empty_item = service_entry(vendor_combo, "")
    check(failures, "厂商汇总：讯飞未开通并禁用",
          xf is not None and not xf[2] and "（未开通）" in xf[1], xf)
    check(failures, "厂商汇总：豆包未开通并禁用",
          db is not None and not db[2] and "（未开通）" in db[1], db)
    check(failures, "厂商汇总：腾讯 2.0 额度不足但 generic 可用，整个厂商可用",
          tx is not None and tx[2] and "（有可用服务）" in tx[1], tx)
    check(failures, "跟随 AstrBot 的厂商项保持可选且不加矩阵状态",
          empty_item is not None and empty_item[2]
          and "（" not in empty_item[1], empty_item)
    check(failures, "厂商结果回来不重建/不改选/不关弹层",
          vendor_combo.count() == count_before
          and vendor_combo.currentIndex() == index_before
          and vendor_combo.currentData() == data_before
          and not changed
          and dialog.session.pending == pending_before
          and vendor_combo.view().isVisible(),
          (vendor_combo.count(), vendor_combo.currentIndex(),
           vendor_combo.currentData(), len(changed), dialog.session.pending))
    vendor_combo.hidePopup()

    txg = service_entry(service_combo, "tx_stream_generic")
    tx2 = service_entry(service_combo, "tx_stream_2")
    tx1 = service_entry(service_combo, "tx_stream_1")
    auto = service_entry(service_combo, "auto")
    check(failures, "厂商结果同步到麦克风服务下拉：generic 可选",
          txg is not None and txg[2] and "（已开通）" in txg[1], txg)
    check(failures, "厂商结果同步到麦克风服务下拉：2.0 禁用",
          tx2 is not None and not tx2[2] and "（额度不足）" in tx2[1], tx2)
    check(failures, "厂商结果同步到麦克风服务下拉：1.0 禁用",
          tx1 is not None and not tx1[2] and "（未开通）" in tx1[1], tx1)
    check(failures, "厂商结果同步后 auto 仍可选",
          auto is not None and auto[2], auto)
    check(failures, "厂商结果不改服务当前选择",
          str(service_combo.currentData()) == "auto", service_combo.currentData())
    routes = getattr(dialog, "_asr_routes", {})
    route = ("tencent", "stream", False)
    check(failures, "厂商汇总与服务下拉共用同一份结果",
          isinstance(routes.get(route), dict)
          and dialog._asr_probe.get("voice.asr_service") is routes.get(route),
          (routes.get(route), dialog._asr_probe.get("voice.asr_service")))
    stored_text = " ".join(vendor_combo.itemText(i) for i in range(vendor_combo.count()))
    stored_text += " ".join(service_combo.itemText(i) for i in range(service_combo.count()))
    check(failures, "厂商/服务标题不显示密钥或原始消息",
          SECRET not in repr(routes) and SECRET not in stored_text,
          (repr(routes), stored_text))

    service_combo.setCurrentIndex(service_combo.findData("tx_stream_2"))
    check(failures, "腾讯厂商有可用服务也不能放行具体不可用服务",
          not dialog._save(False), "save returned True")
    check(failures, "保存拦截用具体服务结果而不是厂商标签",
          "额度不足" in dialog.dirty.text() and "大模型 2.0" in dialog.dirty.text(),
          dialog.dirty.text())
    check(failures, "具体服务保存失败时厂商仍显示有可用服务",
          (service_entry(vendor_combo, "tencent") or (0, "", False))[2],
          service_entry(vendor_combo, "tencent"))

    backend.vendor_mode = False
    backend.probe = copy.deepcopy(TENCENT_VENDOR_DENIED)
    backend.posts.clear()
    host.jobs.clear()
    service_combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    auto = service_entry(service_combo, "auto")
    tx = service_entry(vendor_combo, "tencent")
    check(failures, "具体服务刷新后厂商汇总同步变成未开通",
          tx is not None and not tx[2] and "（未开通）" in tx[1], tx)
    check(failures, "具体服务刷新后 auto 按真实结果禁用",
          auto is not None and not auto[2], auto)
    check(failures, "具体服务刷新不改当前选择",
          str(service_combo.currentData()) == "tx_stream_2",
          service_combo.currentData())
    service_combo.hidePopup()

    backend.probe = copy.deepcopy(TENCENT_VENDOR_GENERIC)
    backend.posts.clear()
    host.jobs.clear()
    service_combo.showPopup()
    app.processEvents()
    host.drain()
    app.processEvents()
    tx = service_entry(vendor_combo, "tencent")
    txg = service_entry(service_combo, "tx_stream_generic")
    check(failures, "具体服务刷新后厂商汇总恢复有可用服务",
          tx is not None and tx[2] and "（有可用服务）" in tx[1], tx)
    check(failures, "具体服务刷新后 generic 恢复可选",
          txg is not None and txg[2] and "（已开通）" in txg[1], txg)
    service_combo.hidePopup()

    begun = begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_VENDOR_DENIED,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_GENERIC})
    finish_vendor_probe(host, app, backend, vendor_combo)
    check(failures, "厂商开通前先禁用",
          not (service_entry(vendor_combo, "xunfei") or (0, "", False))[2],
          service_entry(vendor_combo, "xunfei"))
    begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_VENDOR_RESTORED,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_GENERIC})
    finish_vendor_probe(host, app, backend, vendor_combo)
    xf = service_entry(vendor_combo, "xunfei")
    check(failures, "后台开通后厂商再次展开恢复可选",
          xf is not None and xf[2] and "（有可用服务）" in xf[1], xf)

    vendor_combo.setCurrentIndex(vendor_combo.findData("doubao"))
    auto = service_entry(service_combo, "auto")
    db = service_entry(service_combo, "db_stream")
    check(failures, "切到未开通厂商后服务下拉直接复用并禁用",
          auto is not None and not auto[2]
          and db is not None and not db[2] and "（额度不足）" in db[1],
          (auto, db))
    vendor_combo.setCurrentIndex(vendor_combo.findData("xunfei"))
    rtasr = service_entry(service_combo, "xf_rtasr_llm")
    check(failures, "切到已开通厂商后服务下拉直接复用其探测结果",
          rtasr is not None and rtasr[2] and "（已开通）" in rtasr[1], rtasr)

    before = {value: service_entry(vendor_combo, value)
              for value in ("xunfei", "doubao", "tencent", "")}
    begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_VENDOR_RESTORED,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_GENERIC},
        raise_vendors={"xunfei", "doubao", "tencent"})
    finish_vendor_probe(host, app, backend, vendor_combo)
    after = {value: service_entry(vendor_combo, value)
             for value in ("xunfei", "doubao", "tencent", "")}
    check(failures, "厂商探测失败保留上次文案和可选状态", after == before,
          (before, after))
    check(failures, "厂商探测失败明确提示不代表当前可用",
          "厂商探测失败" in dialog.dirty.text()
          and "上次" in dialog.dirty.text()
          and "不代表当前" in dialog.dirty.text(), dialog.dirty.text())
    rtasr_after = service_entry(service_combo, "xf_rtasr_llm")
    check(failures, "厂商探测失败保留具体服务可选状态",
          rtasr_after is not None and rtasr_after[2]
          and "（已开通）" in rtasr_after[1], rtasr_after)

    begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_VENDOR_NETWORK,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_GENERIC}, barrier=False)
    finish_vendor_probe(host, app, backend)
    xf = service_entry(vendor_combo, "xunfei")
    check(failures, "厂商只有连接失败时文案是连接失败且保留重试入口",
          xf is not None and xf[2] and "（连接失败）" in xf[1]
          and "已开通" not in xf[1], xf)
    vendor_combo.hidePopup()
    dialog.deleteLater()
    app.processEvents()


def test_vendor_probe_astrbot(app, tmp, failures):
    reset_settings(tmp)
    settings.set("voice.asr_vendor", "")
    settings.set("voice.asr_mode", "stream")
    settings.set("voice.asr_service", "auto")
    settings.set("desktop.asr_vendor", "doubao")
    settings.set("desktop.asr_service", "auto")
    backend = Backend()
    console_settings.post_json = backend.post
    console_settings.get_json = backend.get
    host = Host()
    dialog = make_dialog(host, app)
    vendor_combo = dialog._controls["voice.asr_vendor"]
    service_combo = dialog._controls["voice.asr_service"]
    pending_before = dict(dialog.session.pending)
    index_before = vendor_combo.currentIndex()
    check(failures, "向导/设置空 vendor 初始可选",
          str(vendor_combo.currentData()) == ""
          and (service_entry(vendor_combo, "") or (0, "", False))[2],
          (vendor_combo.currentData(), service_entry(vendor_combo, "")))
    begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_VENDOR_RESTORED,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_GENERIC})
    posts = finish_vendor_probe(host, app, backend)
    probed_vendors = [payload.get("vendor") for _url, payload in posts]
    check(failures, "空 vendor 不进入矩阵探测请求",
          len(posts) == 3
          and set(probed_vendors) == {"xunfei", "doubao", "tencent"}
          and "" not in probed_vendors,
          probed_vendors)
    check(failures, "空 vendor 结果回来后仍可选且不加后缀",
          (service_entry(vendor_combo, "") or (0, "", False))[2]
          and "（" not in (service_entry(vendor_combo, "") or (0, "", True))[1],
          service_entry(vendor_combo, ""))
    check(failures, "空 vendor 当前值不被矩阵结果改选",
          vendor_combo.currentIndex() == index_before
          and str(vendor_combo.currentData()) == ""
          and dialog.session.pending == pending_before,
          (vendor_combo.currentIndex(), vendor_combo.currentData(),
           dialog.session.pending))
    astrbot_items = {combo_item[0]: combo_item
                     for combo_item in (service_entry(service_combo, value)
                                        for value in ("auto", "astrbot-current"))}
    check(failures, "空 vendor 下 AstrBot 服务项不被矩阵结果禁用",
          all(item is not None and item[2] for item in astrbot_items.values()),
          astrbot_items)
    check(failures, "空 vendor 不产生矩阵保存错误",
          console_settings.probe_route_error(
              "麦克风识别", "", "", "auto", False, {}) == "",
          console_settings.probe_route_error(
              "麦克风识别", "", "", "auto", False, {}))
    vendor_combo.hidePopup()
    dialog.deleteLater()
    app.processEvents()


def test_vendor_probe_desktop(app, tmp, failures):
    reset_settings(tmp)
    settings.set("voice.asr_vendor", "tencent")
    settings.set("voice.asr_mode", "stream")
    settings.set("voice.asr_service", "auto")
    settings.set("desktop.asr_vendor", "xunfei")
    settings.set("desktop.asr_service", "auto")
    backend = Backend()
    console_settings.post_json = backend.post
    console_settings.get_json = backend.get
    host = Host()
    dialog = make_dialog(host, app)
    vendor_combo = dialog._controls["desktop.asr_vendor"]
    service_combo = dialog._controls["desktop.asr_service"]
    combo_type = getattr(console_settings, "ServiceCombo", None)
    check(failures, "电脑声音厂商下拉也走展开钩子",
          combo_type is not None and isinstance(vendor_combo, combo_type),
          type(vendor_combo).__name__)
    pending_before = dict(dialog.session.pending)
    index_before = vendor_combo.currentIndex()
    begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_VENDOR_RESTORED,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_DENIED})
    posts = finish_vendor_probe(host, app, backend)
    payloads = vendor_payloads(posts)
    for vendor in ("xunfei", "doubao", "tencent"):
        payload = payloads.get(vendor) or {}
        check(failures, f"电脑声音厂商探测 {vendor} 用持续流式",
              payload.get("mode") == "stream"
              and payload.get("services") == asr_matrix.chain(vendor, "stream", "auto")
              and payload.get("require_continuous") is True,
              payload)
    xf = service_entry(vendor_combo, "xunfei")
    check(failures, "电脑声音厂商汇总按持续流式服务判断",
          xf is not None and xf[2] and "（有可用服务）" in xf[1], xf)
    rtasr = service_entry(service_combo, "xf_rtasr_llm")
    classic = service_entry(service_combo, "xf_iat_classic")
    check(failures, "电脑声音厂商结果同步 RTASR 可选",
          rtasr is not None and rtasr[2] and "（已开通）" in rtasr[1], rtasr)
    check(failures, "电脑声音 classic 仍仅整段并禁用",
          classic is not None and not classic[2] and "（仅整段）" in classic[1],
          classic)
    check(failures, "电脑声音厂商探测不改当前厂商/服务/pending",
          vendor_combo.currentIndex() == index_before
          and dialog.session.pending == pending_before
          and str(service_combo.currentData()) == "auto",
          (vendor_combo.currentIndex(), dialog.session.pending,
           service_combo.currentData()))
    vendor_combo.hidePopup()

    begin_vendor_probe(
        vendor_combo, backend, host, app,
        {"xunfei": XUNFEI_DESKTOP_CLASSIC_ONLY,
         "doubao": DOUBAO_VENDOR_DENIED,
         "tencent": TENCENT_VENDOR_DENIED}, barrier=False)
    finish_vendor_probe(host, app, backend)
    xf = service_entry(vendor_combo, "xunfei")
    check(failures, "仅整段服务的 allowed=true 不能把桌面厂商标成可用",
          xf is not None and not xf[2] and "有可用服务" not in xf[1], xf)
    vendor_combo.hidePopup()
    dialog.deleteLater()
    app.processEvents()


def test_wizard_vendor_probe(app, tmp, failures):
    reset_settings(tmp)
    settings.set("voice.asr_vendor", "tencent")
    settings.set("voice.asr_mode", "stream")
    settings.set("voice.asr_service", "auto")
    backend = Backend()
    backend.vendor_responses = {
        "xunfei": XUNFEI_VENDOR_DENIED,
        "doubao": DOUBAO_VENDOR_DENIED,
        "tencent": TENCENT_VENDOR_GENERIC,
    }
    console_wizard.post_json = backend.post
    console_wizard.get_json = backend.get
    setup_check.check_all = lambda: {"items": []}
    host = Host()
    wizard = console_wizard.SetupWizardDialog(host)
    wizard.show()
    app.processEvents()
    host.drain()
    app.processEvents()
    combo_type = getattr(console_settings, "ServiceCombo", None)
    check(failures, "向导厂商下拉复用 ServiceCombo",
          combo_type is not None and isinstance(wizard.vendor, combo_type),
          type(wizard.vendor).__name__)
    pending_before = dict(wizard.session.pending)
    index_before = wizard.vendor.currentIndex()
    changed = []
    wizard.vendor.currentIndexChanged.connect(lambda *args: changed.append(1))
    begun = begin_vendor_probe(
        wizard.vendor, backend, host, app, backend.vendor_responses)
    check(failures, "向导厂商展开排后台聚合任务", begun["jobs"] == 1,
          begun["jobs"])
    check(failures, "向导厂商展开不阻塞 GUI 线程", not begun["posts"],
          begun["posts"])
    check(failures, "向导厂商探测期间弹层保持展开",
          wizard.vendor.view().isVisible(), wizard.vendor.view().isVisible())
    posts = finish_vendor_probe(host, app, backend)
    payloads = vendor_payloads(posts)
    for vendor in ("xunfei", "doubao", "tencent"):
        payload = payloads.get(vendor) or {}
        check(failures, f"向导厂商探测 {vendor} 参数正确",
              payload.get("vendor") == vendor
              and payload.get("mode") == "stream"
              and payload.get("services") == asr_matrix.chain(vendor, "stream", "auto")
              and payload.get("require_continuous") is False,
              payload)
    tx = service_entry(wizard.vendor, "tencent")
    txg = service_entry(wizard.service, "tx_stream_generic")
    check(failures, "向导厂商汇总与具体服务共用结果",
          tx is not None and tx[2] and "（有可用服务）" in tx[1]
          and txg is not None and txg[2] and "（已开通）" in txg[1],
          (tx, txg))
    check(failures, "向导厂商探测不改当前值/pending/弹层",
          wizard.vendor.currentIndex() == index_before
          and str(wizard.vendor.currentData()) == "tencent"
          and not changed
          and wizard.session.pending == pending_before
          and wizard.vendor.view().isVisible(),
          (wizard.vendor.currentIndex(), wizard.vendor.currentData(),
           len(changed), wizard.session.pending))
    wizard.service.setCurrentIndex(wizard.service.findData("tx_stream_2"))
    wizard._finish()
    check(failures, "向导保存仍由具体服务结果拦截",
          wizard.result() != 1 and "额度不足" in wizard.error.text(),
          (wizard.result(), wizard.error.text()))
    wizard.vendor.hidePopup()

    before = {value: service_entry(wizard.vendor, value)
              for value in ("xunfei", "doubao", "tencent", "")}
    begin_vendor_probe(
        wizard.vendor, backend, host, app, backend.vendor_responses,
        raise_vendors={"xunfei", "doubao", "tencent"})
    finish_vendor_probe(host, app, backend)
    after = {value: service_entry(wizard.vendor, value)
             for value in ("xunfei", "doubao", "tencent", "")}
    check(failures, "向导厂商失败保留上次状态", after == before, (before, after))
    check(failures, "向导厂商失败明确提示",
          "厂商探测失败" in wizard.error.text()
          and "不代表当前" in wizard.error.text(), wizard.error.text())
    wizard.deleteLater()
    app.processEvents()


def test_wizard(app, tmp, failures):
    reset_settings(tmp)
    settings.set("voice.asr_vendor", "xunfei")
    settings.set("voice.asr_mode", "stream")
    settings.set("voice.asr_service", "auto")
    backend = Backend()
    backend.probe = copy.deepcopy(XUNFEI_WIZARD)
    console_wizard.post_json = backend.post
    console_wizard.get_json = backend.get
    setup_check.check_all = lambda: {"items": []}
    host = Host()
    wizard = console_wizard.SetupWizardDialog(host)
    wizard.show()
    app.processEvents()
    host.drain()
    app.processEvents()

    service_combo_type = getattr(console_settings, "ServiceCombo", None)
    check(failures, "向导复用统一服务下拉",
          service_combo_type is not None
          and isinstance(wizard.service, service_combo_type),
          type(wizard.service).__name__)
    rtasr_index = wizard.service.findData("xf_rtasr_llm")
    wizard.service.setCurrentIndex(rtasr_index)
    pending_before = dict(wizard.session.pending)
    count_before = wizard.service.count()
    index_before = wizard.service.currentIndex()
    changed = []
    wizard.service.currentIndexChanged.connect(lambda *args: changed.append(1))
    backend.posts.clear()
    host.jobs.clear()
    wizard.service.showPopup()
    app.processEvents()
    check(failures, "向导展开排一个探测任务", len(host.jobs) == 1, len(host.jobs))
    check(failures, "向导展开不阻塞 GUI 线程", not backend.probe_posts(),
          backend.probe_posts())
    check(failures, "向导探测期间选项暂时禁用",
          not any(all_items(wizard.service)), all_items(wizard.service))
    check(failures, "向导探测期间弹层保持展开", wizard.service.view().isVisible(),
          wizard.service.view().isVisible())
    wizard.service.showPopup()
    app.processEvents()
    check(failures, "向导重复展开不重复打飞请求", len(host.jobs) == 1,
          len(host.jobs))
    host.drain()
    app.processEvents()
    check(failures, "向导结果回来弹层保持展开", wizard.service.view().isVisible(),
          wizard.service.view().isVisible())
    check(failures, "向导结果回来不改当前选项和 pending",
          wizard.service.currentIndex() == index_before
          and wizard.service.currentData() == "xf_rtasr_llm"
          and wizard.service.count() == count_before
          and not changed
          and wizard.session.pending == pending_before,
          (wizard.service.currentIndex(), wizard.service.currentData(),
           wizard.service.count(), len(changed), wizard.session.pending))
    probe_posts = backend.probe_posts()
    check(failures, "向导探测请求参数正确",
          len(probe_posts) == 1
          and probe_posts[0][1] == {"vendor": "xunfei", "mode": "stream",
                                    "services": ["xf_rtasr_llm", "xf_iat_llm_2",
                                                 "xf_iat_llm_1", "xf_iat_llm_multi",
                                                 "xf_iat_llm_dialect", "xf_iat_classic"],
                                    "require_continuous": False},
          probe_posts)
    rtasr = service_entry(wizard.service, "xf_rtasr_llm")
    classic = service_entry(wizard.service, "xf_iat_classic")
    check(failures, "向导按 allowed 禁用未开通服务",
          rtasr is not None and not rtasr[2] and "（未开通）" in rtasr[1], rtasr)
    check(failures, "向导麦克风 classic 可选且不标仅整段",
          classic is not None and classic[2] and "已开通" in classic[1]
          and "仅整段" not in classic[1], classic)
    wizard.service.setCurrentIndex(wizard.service.findData("xf_rtasr_llm"))
    check(failures, "向导当前不可用服务不被静默改选",
          wizard.service.currentData() == "xf_rtasr_llm",
          wizard.service.currentData())
    route_error = wizard._asr_route_error()
    check(failures, "向导保存前拦截未开通服务",
          "未开通" in route_error and "大模型" in route_error, route_error)
    wizard._finish()
    check(failures, "向导未开通服务不能完成并应用", wizard.result() != 1,
          wizard.result())
    wizard.service.hidePopup()

    backend.posts.clear()
    host.jobs.clear()
    wizard.service.showPopup()
    app.processEvents()
    check(failures, "向导第二次展开重新检测", len(host.jobs) == 1,
          len(host.jobs))
    host.drain()
    app.processEvents()
    wizard.service.hidePopup()

    backend.posts.clear()
    host.jobs.clear()
    wizard.service.showPopup()
    app.processEvents()
    before = copy.deepcopy(wizard._probe_results)
    wizard._allow_close = True
    wizard.reject()
    check(failures, "取消关闭向导也会停止识别回调", wizard._closed,
          wizard._closed)
    try:
        host.drain()
        app.processEvents()
    except Exception as error:  # noqa: BLE001 - 关闭后回调必须完全静默
        failures.append(f"关闭向导后的探测回调抛了异常：{error}")
    check(failures, "关闭向导后探测回调不改状态",
          wizard._probe_results == before, wizard._probe_results)
    wizard.deleteLater()
    app.processEvents()


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        test_settings(app, tmp, failures)
        test_vendor_probe_voice(app, tmp, failures)
        test_vendor_probe_astrbot(app, tmp, failures)
        test_vendor_probe_desktop(app, tmp, failures)
        test_wizard(app, tmp, failures)
        test_wizard_vendor_probe(app, tmp, failures)
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("识别服务/厂商展开探测测试通过：并发 / 汇总 / 共享状态 / 保存拦截")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
