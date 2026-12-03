"""任务导向的设置窗口：唯一目录、编辑会话、统一外壳与保存热重载。"""
from __future__ import annotations

import math
import threading

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QToolTip,
    QVBoxLayout,
    QWidget,
)

import console_state as state
from console_helpers import (
    get_json,
    load_autostart,
    log_action,
    post_json,
    set_autostart,
)
from console_icons import eye_icon
from console_shell import (
    ThemeAwareDialog,
    VectorButton,
    confirm_dialog,
    dialog_header,
    make_card,
    standard_button,
)
from console_widgets import NoWheelCombo, ToggleSwitch, install_rounded_popup
from lib import asr_matrix, settings, settings_catalog, version
from lib.settings_session import SettingsSession
from logger import get_logger

log = get_logger("console")


def _cache_error_text(error):
    text = str(error)
    if "409" in text:
        return "正在播放或准备翻唱，请先暂停后再清理缓存"
    return f"清理失败：{text}"


LABELS = {
    "voice.latency_profile": "回复延迟",
    "voice.context_profile": "拼接模式",
    "voice.direct_context": "最近对话条数",
    "live.context_minutes": "小结间隔",
    "live.danmaku_count": "现场弹幕条数",
    "live.danmaku_chars": "每条弹幕字数",
    "live.screen_chars": "屏幕描述字数",
    "live.total_chars": "现场摘要总字数",
    "voice.direct": "语音回复走直连",
    "danmaku.direct": "弹幕回复走直连",
    "voice.direct_web": "允许联网查询",
    "voice.direct_tools": "允许调用工具",
    "voice.rvc_enabled": "启用 RVC 翻唱",
    "voice.cache_limit_mb": "歌曲缓存上限",
    "mic.reply_all": "回复所有麦克风语音",
    "mic.reply_per_minute": "每分钟最多回复",
    "mic.reply_cooldown": "两次回复最小间隔",
    "mic.reply_cap": "最多积压段数",
    "mic.burst_silence": "停顿多久算说完",
    "mic.max_span": "最长合并时长",
    "voice.mic_silence": "句末静音",
    "voice.mic_merge": "相邻片段合并",
    "voice.mic_vad_threshold": "人声检测灵敏度",
    "voice.mic_vad_min_speech": "最短人声",
    "desktop.stt_vad_silence": "断句静音",
    "desktop.stt_max_speak": "最长一句",
    "desktop.stt_end_window": "断句窗口",
}


def label_for(key: str) -> str:
    if key in LABELS:
        return LABELS[key]
    return str(settings.SCHEMA[key].get("label") or key).replace(" · ", " · ")


def proactive_values(values: dict | None = None) -> tuple[dict, str, bool]:
    """统一读取主动发言的最终状态：开关、active_gap、句数、上下文与实际速率。

    只消费 lib.reply_performance 的 enabled/effective/describe，不在界面重算倍率。
    关闭时把展示用的间隔压到 0，避免界面继续显示一个“已生效”的间隔。
    """
    from lib import reply_performance

    data = settings.all() | dict(values or {})
    state = reply_performance.effective(data)
    allowed_fn = getattr(reply_performance, "enabled", None)
    if callable(allowed_fn):
        try:
            allowed = bool(allowed_fn(data))
        except TypeError:  # 兼容不接受 values 的旧签名
            allowed = bool(data.get("chat.recall", True)) and float(
                state.get("active_gap") or 0) > 0
    else:
        allowed = bool(data.get("chat.recall", True)) and float(
            state.get("active_gap") or 0) > 0
    if not allowed:
        data = dict(data)
        data["chat.min_gap"] = 0
        state = reply_performance.effective(data)
    return state, reply_performance.describe(data), allowed


def proactive_status_text(state: dict, allowed: bool) -> str:
    """面板状态栏用的短句：显示最终 active_gap、句数与上下文，不重复倍率。"""
    from lib import reply_performance

    if not allowed or float(state.get("active_gap") or 0) <= 0:
        return "主动发言：已关闭（间隔为 0）"
    frequency = reply_performance.FREQUENCY_LABELS.get(str(state.get("frequency")), "正常")
    if state.get("automatic"):
        frequency = "自动 · 当前" + frequency
    context = reply_performance.CONTEXT_LABELS.get(str(state.get("context_profile")), "自定义")
    return (f"主动发言：{frequency} · 实际间隔 {float(state.get('active_gap') or 0):g} 秒"
            f" · 最多 {int(state.get('sentence_limit') or 0)} 句 · {context}上下文")


def route_services(vendor: str, mode: str, require_continuous: bool = False) -> list[dict]:
    """当前厂商/模式下真正能进入生效配置的服务。"""
    if not vendor:
        return []
    return [item for item in asr_matrix.services(vendor, mode)
            if item["wired"] and (item["continuous"] or not require_continuous)]


def route_available(vendor: str, mode: str, service: str = "auto",
                    require_continuous: bool = False) -> bool:
    """设置页和向导共用的可选谓词：厂商、模式、接入、持续流式都要对上。"""
    if not vendor:
        # 跟随 AstrBot 时服务项是外部提供商 id，不在能力矩阵里，不能据此禁用。
        return True
    items = route_services(vendor, mode, require_continuous)
    if not items:
        return False
    if service in ("", "auto"):
        return True
    return any(item["key"] == str(service) for item in items)


def asr_route_error(label: str, vendor: str, mode: str, service: str = "auto",
                    require_continuous: bool = False) -> str:
    """不可保存时的给人话说明；可用返回空串。"""
    if not vendor:
        return ""
    items = route_services(vendor, mode, require_continuous)
    if service in ("", "auto"):
        if items:
            return ""
        suffix = "持续流式" if require_continuous else ""
        return (f"{label}：{asr_matrix.vendor_label(vendor)} · "
                f"{asr_matrix.mode_label(mode)} 没有已接入的{suffix}服务；"
                "自动模式也不能保存，请换模式或厂商")
    if any(item["key"] == str(service) for item in items):
        return ""
    cap = asr_matrix.capability(service)
    if not cap["wired"]:
        reason = "未接入"
    elif require_continuous and not cap["continuous"]:
        reason = "不支持持续流式"
    elif cap["vendor"] != vendor or cap["mode"] != mode:
        reason = "不属于当前厂商和模式"
    else:
        reason = "当前不可用"
    return f"{label}：所选服务「{asr_matrix.label(service)}」{reason}；请重新选择"


def asr_error_category(text: str, vendor: str) -> str:
    """把厂商/账号错误归到设置页能说清的几类。"""
    hint = asr_matrix.explain(str(text or ""), vendor) or ""
    combined = f"{text} {hint}".lower()
    rules = (
        ("未授权", ("未授权", "未开通", "licc", "usernotregistered", "未注册")),
        ("密钥错误", ("密钥", "鉴权", "签名", "authfailure", "401", "api key")),
        ("额度不足", ("额度", "欠费", "资源包", "userhasnoamount", "4004", "4002")),
        ("协议不支持", ("协议", "不支持", "未接入", "not support", "unsupported", "10163")),
    )
    for category, words in rules:
        if any(word in combined for word in words):
            return category
    return "识别异常"


def authorization_status_label(value, vendor: str = "") -> str:
    """账号状态只回真实证据；未检测/已授权不加异常标签。"""
    if value is None or value is True:
        return ""
    if value is False:
        return "未授权"
    text = str(value or "").strip()
    if not text or text in (asr_matrix.AUTHORIZATION_UNDETECTED,
                            asr_matrix.AUTHORIZATION_GRANTED):
        return ""
    if text in ("未授权", "密钥错误", "额度不足", "协议不支持", "读取失败"):
        return text
    category = asr_error_category(text, vendor)
    return category if category in ("未授权", "密钥错误", "额度不足", "协议不支持") else ""


PROBE_STATUSES = ("已开通", "未开通", "密钥错误", "额度不足",
                  "协议不支持", "未接入", "仅整段", "连接失败")
PROBE_OPENED = "已开通"
PROBE_NOT_OPENED = "未开通"
PROBE_CONNECTION_FAILED = "连接失败"
PROBE_BLOCKED_STATUSES = ("未开通", "密钥错误", "额度不足", "协议不支持",
                          "未接入", "仅整段")


def probe_status(value) -> str:
    """只接受 /asr/probe 明确给出的状态；未知文本不猜。"""
    text = str(value or "").strip()
    return text if text in PROBE_STATUSES else ""


def service_choice_title(item: dict, require_continuous: bool = False,
                         authorization=None, probe_status_text=None) -> str:
    """服务下拉唯一标题规则：未接入/仅整段优先，其次追加实时探测状态。"""
    title = str(item.get("name") or item.get("key") or "")
    if not item.get("wired"):
        return title + "（未接入）"
    if require_continuous and not item.get("continuous"):
        return title + "（仅整段）"
    live = probe_status(probe_status_text)
    if live:
        return title + f"（{live}）"
    status = authorization_status_label(authorization, str(item.get("vendor") or ""))
    return title + (f"（{status}）" if status else "")


def parse_probe_results(payload, services) -> dict:
    """把 /asr/probe 响应压成 allowed/status；不保留消息、密钥或原始响应。"""
    if not isinstance(payload, dict):
        return {}
    raw = payload.get("results")
    if not isinstance(raw, dict):
        return {}
    rows = {}
    for key in services:
        row = raw.get(key)
        if not isinstance(row, dict):
            continue
        allowed = row.get("allowed")
        if not isinstance(allowed, bool):
            continue
        status = probe_status(row.get("status"))
        if status in PROBE_BLOCKED_STATUSES:
            allowed = False
        if not status:
            status = PROBE_OPENED if allowed else PROBE_NOT_OPENED
        rows[str(key)] = {"allowed": allowed, "status": status}
    return rows


def probe_service_allowed(vendor: str, mode: str, service: str,
                          require_continuous: bool = False,
                          results=None) -> bool:
    """静态接入 + 实时 allowed 的统一可选谓词；没有探测项时只看静态能力。"""
    if not vendor:
        # 跟随 AstrBot 时服务项是外部提供商 id，不在能力矩阵里。
        return True
    items = route_services(vendor, mode, require_continuous)
    if service in ("", "auto"):
        if isinstance(results, dict) and results:
            # 有真实探测结果时，auto 只认至少一个 allowed；没探测过的项不算数。
            return any(
                isinstance(results.get(item["key"]), dict)
                and bool(results[item["key"]].get("allowed"))
                for item in items)
        return any(probe_service_allowed(vendor, mode, item["key"],
                                         require_continuous, results)
                   for item in items)
    cap = asr_matrix.capability(service)
    if not cap["wired"]:
        return False
    if require_continuous and not cap["continuous"]:
        return False
    if cap["vendor"] != vendor or cap["mode"] != mode:
        return False
    row = results.get(service) if isinstance(results, dict) else None
    if isinstance(row, dict) and isinstance(row.get("allowed"), bool):
        return bool(row["allowed"])
    return True


def probe_route_error(label: str, vendor: str, mode: str, service: str = "auto",
                      require_continuous: bool = False, results=None) -> str:
    """保存前的实时可用性说明；可用返回空串。"""
    static_error = asr_route_error(label, vendor, mode, service, require_continuous)
    if static_error:
        return static_error
    if not vendor:
        return ""
    if probe_service_allowed(vendor, mode, service, require_continuous, results):
        return ""
    if service in ("", "auto"):
        suffix = "持续流式" if require_continuous else ""
        return (f"{label}：当前厂商和模式没有已开通的{suffix}服务；"
                "自动模式也不能保存，请先开通或手动选择可用服务")
    row = (results or {}).get(str(service)) if isinstance(results, dict) else {}
    status = probe_status((row or {}).get("status")) or PROBE_NOT_OPENED
    name = asr_matrix.label(service)
    if status == PROBE_CONNECTION_FAILED:
        return (f"{label}：所选服务「{name}」探测连接失败；"
                "可以重新展开下拉重试，确认能连接后再保存")
    return f"{label}：所选服务「{name}」（{status}），当前不可用；请重新选择"


VENDOR_PROBE_ORDER = ("xunfei", "doubao", "tencent")
VENDOR_HAS_SERVICE = "有可用服务"
VENDOR_NOT_OPENED = "未开通"
VENDOR_CONNECTION_FAILED = "连接失败"


def _vendor_eligible_rows(table, vendor: str, mode: str,
                          require_continuous: bool) -> list:
    """厂商汇总只统计当前路线真正可选的（已接入/持续流式）服务。"""
    if not isinstance(table, dict):
        return []
    eligible = {item["key"] for item in route_services(vendor, mode, require_continuous)}
    return [(service, row) for service, row in table.items()
            if service in eligible and isinstance(row, dict)]


def vendor_probe_status(table, vendor: str = "", mode: str = "stream",
                        require_continuous: bool = False) -> str:
    """厂商文案：有已开通→有可用服务；只有连接失败→连接失败；否则未开通。"""
    rows = [row for _service, row in
            _vendor_eligible_rows(table, vendor, mode, require_continuous)]
    if not rows:
        return VENDOR_NOT_OPENED if isinstance(table, dict) and table else ""
    if any(bool(row.get("allowed")) and probe_status(row.get("status")) == PROBE_OPENED
           for row in rows):
        return VENDOR_HAS_SERVICE
    if any(probe_status(row.get("status")) == PROBE_CONNECTION_FAILED for row in rows):
        return VENDOR_CONNECTION_FAILED
    return VENDOR_NOT_OPENED


def vendor_probe_available(table, vendor: str = "", mode: str = "stream",
                           require_continuous: bool = False) -> bool:
    """厂商可选：至少一个当前路线可用的服务 allowed=true；没有探测数据时不拦。"""
    rows = [row for _service, row in
            _vendor_eligible_rows(table, vendor, mode, require_continuous)]
    if not rows:
        return not (isinstance(table, dict) and table)
    return any(bool(row.get("allowed")) for row in rows)


def apply_vendor_probe_items(combo, mode: str, require_continuous: bool,
                             tables, errors=None) -> None:
    """原地更新厂商标题/可用性；空 vendor 跟随 AstrBot，永远可选。"""
    tables = tables if isinstance(tables, dict) else {}
    errors = errors if isinstance(errors, dict) else {}
    for index in range(combo.count()):
        vendor = str(combo.itemData(index) or "")
        item = combo.model().item(index)
        if not vendor:
            item.setEnabled(True)
            continue
        table = tables.get(vendor) if isinstance(tables.get(vendor), dict) else {}
        status = vendor_probe_status(table, vendor, mode, require_continuous)
        if not status and vendor in errors and not table:
            status = VENDOR_CONNECTION_FAILED
        title = asr_matrix.vendor_label(vendor) or combo.itemText(index)
        if status:
            title += f"（{status}）"
        if combo.itemText(index) != title:
            combo.setItemText(index, title)
        static_ok = bool(route_services(vendor, mode, require_continuous))
        item.setEnabled(static_ok and vendor_probe_available(
            table, vendor, mode, require_continuous))


def set_vendor_items_pending(combo) -> None:
    """厂商探测期间只禁用矩阵厂商；跟随 AstrBot 的空项保持可选。"""
    for index in range(combo.count()):
        combo.model().item(index).setEnabled(not str(combo.itemData(index) or ""))


def vendor_probe_payloads(vendors, mode: str, require_continuous: bool) -> list:
    """每个厂商一条 /asr/probe，services 用默认矩阵链。"""
    payloads = []
    for vendor in vendors:
        services = asr_matrix.chain(vendor, mode, "auto")
        if not services:
            continue
        payloads.append((vendor, {
            "vendor": vendor,
            "mode": mode,
            "services": services,
            "require_continuous": bool(require_continuous),
        }))
    return payloads


def run_vendor_probes(post, payloads) -> dict:
    """后台线程内并发跑多个厂商；单个厂商失败不拖垮其它厂商。"""
    results, errors = {}, {}
    if not payloads:
        return {"results": results, "errors": errors}
    lock = threading.Lock()

    def call(vendor, payload):
        try:
            response = post(state.QUEUE + "/asr/probe", payload)
        except Exception as error:  # noqa: BLE001 - 单个厂商失败不能拖垮整次探测
            with lock:
                errors[vendor] = error
        else:
            with lock:
                results[vendor] = response

    threads = [threading.Thread(target=call, args=(vendor, payload), daemon=True)
               for vendor, payload in payloads]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return {"results": results, "errors": errors}


def set_service_items_pending(combo, pending: bool) -> None:
    """探测期间先全部禁用；结果回来再按 allowed 逐条恢复。"""
    for index in range(combo.count()):
        combo.model().item(index).setEnabled(not pending)


def apply_service_probe_items(combo, vendor: str, mode: str,
                              require_continuous: bool, results,
                              authorization=None) -> None:
    """只原地改文字和可用性，不重建、不改当前选项、不关弹层。"""
    results = results if isinstance(results, dict) else {}
    auth = authorization if isinstance(authorization, dict) else {}
    by_key = {item["key"]: item for item in asr_matrix.services(vendor, mode)}
    for index in range(combo.count()):
        value = str(combo.itemData(index) or "")
        combo.model().item(index).setEnabled(
            probe_service_allowed(vendor, mode, value, require_continuous, results))
        item = by_key.get(value)
        if item is None:
            continue
        row = results.get(value) if isinstance(results.get(value), dict) else {}
        title = service_choice_title(item, require_continuous, auth.get(value),
                                     row.get("status"))
        if combo.itemText(index) != title:
            combo.setItemText(index, title)


class ServiceCombo(NoWheelCombo):
    """展开前回调：QComboBox 没有 aboutToShow，showPopup 就是展开入口。"""

    def __init__(self, about_to_show=None, parent=None):
        super().__init__(parent)
        self._about_to_show = about_to_show

    def showPopup(self) -> None:
        callback = self._about_to_show
        if callable(callback):
            try:
                callback()
            except Exception as error:  # noqa: BLE001 - 探测失败不能拦住下拉
                log.warning("[设置] 识别服务展开探测失败：%s", error)
        super().showPopup()


def fill_service_combo(combo, choices, current: str, vendor: str, mode: str,
                       require_continuous: bool = False) -> str:
    """按同一谓词填服务下拉；未接入项保留但不可选，返回最终显示值。"""
    current = str(current or "auto")
    enabled = []
    combo.blockSignals(True)
    try:
        combo.clear()
        for value, title in choices:
            value = str(value)
            combo.addItem(str(title), value)
            allowed = route_available(vendor, mode, value, require_continuous)
            combo.model().item(combo.count() - 1).setEnabled(allowed)
            if allowed:
                enabled.append(value)
        if current in enabled:
            chosen = current
        elif "auto" in enabled:
            chosen = "auto"
        elif enabled:
            chosen = enabled[0]
        else:
            chosen = current
        index = combo.findData(chosen)
        if index < 0:
            index = combo.findData("auto")
        combo.setCurrentIndex(max(index, 0))
    finally:
        combo.blockSignals(False)
    return str(combo.currentData() or "auto")


class Stepper(QWidget):
    """统一的「减 / 数值 / 加 / 单位」步进器：数值可直接编辑。"""

    def __init__(self, key: str, on_change, on_invalid=None, parent=None):
        super().__init__(parent)
        self.key = key
        self.on_change = on_change
        self.on_invalid = on_invalid
        spec = settings.SCHEMA[key]
        self.integer = spec["type"] is int
        self.low = float(spec["min"])
        self.high = float(spec["max"])
        self.step = float(spec.get("step") or (1 if self.integer else 0.1))
        self.unit = str(spec.get("unit") or "")
        self._value = float(settings.get(key))
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.minus = VectorButton("minus")
        self.plus = VectorButton("plus")
        self.minus.setAccessibleName("减少")
        self.plus.setAccessibleName("增加")
        self.value_edit = QLineEdit()
        self.value_edit.setMinimumWidth(82)
        self.value_edit.setFixedHeight(32)
        self.value_edit.setAlignment(Qt.AlignCenter)
        self.value_edit.setAccessibleName(label_for(key))
        row.addWidget(self.minus, 0, Qt.AlignVCenter)
        row.addWidget(self.value_edit, 0, Qt.AlignVCenter)
        row.addWidget(self.plus, 0, Qt.AlignVCenter)
        self.unit_label = None
        if self.unit:
            self.unit_label = QLabel(self.unit)
            self.unit_label.setObjectName("muted")
            self.unit_label.setFixedHeight(32)
            self.unit_label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self.unit_label.setMinimumWidth(self.unit_label.sizeHint().width())
            row.addWidget(self.unit_label, 0, Qt.AlignVCenter)
        row.addStretch(1)
        self.setFixedHeight(32)
        self.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.minus.clicked.connect(lambda: self.bump(-1))
        self.plus.clicked.connect(lambda: self.bump(1))
        self.value_edit.editingFinished.connect(self._commit_text)
        self.value_edit.returnPressed.connect(self._commit_text)
        self.set_value(self._value)

    def _sync_unit_width(self) -> None:
        """单位宽度按当前字体重新量：最终 QSS/字体变化后不能沿用构造时的旧宽度。"""
        label = getattr(self, "unit_label", None)
        if label is None:
            return
        needed = label.fontMetrics().horizontalAdvance(label.text())
        if label.minimumWidth() != needed:
            label.setMinimumWidth(needed)
        label.updateGeometry()
        self.updateGeometry()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.StyleChange, QEvent.Type.FontChange):
            self._sync_unit_width()

    @property
    def value(self):
        return int(self._value) if self.integer else self._value

    def _display(self, value) -> str:
        if self.integer:
            return str(int(value))
        text = f"{float(value):.2f}".rstrip("0").rstrip(".")
        return text or "0"

    def _range_text(self) -> str:
        return f"{self._display(self.low)}–{self._display(self.high)}"

    def set_value(self, value):
        self._value = min(self.high, max(self.low, float(value)))
        self.value_edit.setText(self._display(self._value))

    def _invalid(self, message: str) -> None:
        if callable(self.on_invalid):
            self.on_invalid(message)
        else:
            QToolTip.showText(
                self.value_edit.mapToGlobal(self.value_edit.rect().bottomLeft()),
                message, self.value_edit)

    def _commit_text(self):
        text = self.value_edit.text().strip()
        try:
            value = int(text) if self.integer else float(text)
            if not math.isfinite(value):
                raise ValueError
        except (TypeError, ValueError):
            self.set_value(self._value)
            self._invalid(f"请输入 {self._range_text()} 之间的数字，"
                          f"已恢复为 {self._display(self._value)}")
            return
        if value < self.low or value > self.high:
            self.set_value(self._value)
            self._invalid(f"超出允许范围（{self._range_text()}），"
                          f"已恢复为 {self._display(self._value)}")
            return
        if value == self._value:
            self.set_value(value)
            return
        self.set_value(value)
        self.on_change(self.key, self.value)

    def bump(self, direction: int):
        target = self._value + direction * self.step
        target = min(self.high, max(self.low, target))
        value = round(target) if self.integer else round(target, 2)
        if value == self.value:
            self.set_value(value)
            return
        self.set_value(value)
        self.on_change(self.key, self.value)


class SettingsDialog(ThemeAwareDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.host = parent
        self.session = SettingsSession()
        self._controls = {}
        self._labels = {}
        self._cards = []
        self._updating = False
        self._source_origin = {"mode": "douyin", "douyin_room": "", "bilibili_room": ""}
        self._source_touched = False
        self._allow_close = False
        self.matrix_card = None
        self.matrix_rows = {}
        self.matrix_state_label = None
        self.asr_param_note = None
        self._closed = False
        self._corrected_keys = set()
        self._asr_authorization = {}
        self._asr_probe = {}
        self._asr_probe_inflight = {}
        self._asr_probe_gen = {}
        self._asr_probe_notices = {}
        self._asr_routes = {}
        self._asr_vendor_inflight = {}
        self._asr_vendor_gen = {}
        self._asr_vendor_errors = {}
        self._asr_vendor_notices = {}
        self.setWindowTitle("设置")
        self.setMinimumSize(900, 640)
        self.resize(1080, 780)
        self._center_on_host()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 14, 16, 16)
        outer.setSpacing(10)
        outer.addLayout(dialog_header(self, "设置", "按任务分类；修改后统一保存"))
        search_row = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜索设置项、用途或关键字")
        self.search.setClearButtonEnabled(True)
        search_row.addWidget(self.search, 1)
        outer.addLayout(search_row)

        body = QHBoxLayout()
        body.setSpacing(12)
        self.nav = QListWidget()
        self.nav.setObjectName("nav")
        self.nav.setFixedWidth(174)
        for section in settings_catalog.SECTIONS:
            item = QListWidgetItem(section["title"])
            item.setData(Qt.UserRole, section["id"])
            item.setToolTip(section["hint"])
            self.nav.addItem(item)
        self.nav.currentRowChanged.connect(self._navigate)
        body.addWidget(self.nav)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        for section in settings_catalog.SECTIONS:
            self._build_section(section)
        self.nav.setCurrentRow(0)
        self.search.textChanged.connect(self._filter)

        self.dirty = QLabel("没有未保存改动")
        self.dirty.setObjectName("muted")
        self.dirty.setWordWrap(True)
        outer.addWidget(self.dirty)
        footer = QHBoxLayout()
        reset = standard_button("恢复本页默认")
        reset.clicked.connect(self._reset_page)
        footer.addWidget(reset)
        apply_button = standard_button("应用")
        apply_button.clicked.connect(lambda: self._save(False))
        footer.addWidget(apply_button)
        footer.addStretch(1)
        cancel = standard_button("取消")
        cancel.clicked.connect(self.reject)
        save = standard_button("保存并关闭", primary=True, width=112)
        save.clicked.connect(lambda: self._save(True))
        footer.addWidget(cancel)
        footer.addWidget(save)
        outer.addLayout(footer)
        self._refresh_dirty()
        self._sync_proactive_display()

        self._refresh_source()
        self._refresh_capture()
        self._refresh_netease()
        self._refresh_cache()
        self._refresh_asr_matrix()
        self.capture_timer = QTimer(self)
        self.capture_timer.setInterval(15000)
        self.capture_timer.timeout.connect(self._refresh_capture)
        self.capture_timer.start()
        self.asr_timer = QTimer(self)
        self.asr_timer.setInterval(15000)
        self.asr_timer.timeout.connect(self._refresh_asr_matrix)
        self.asr_timer.start()
        QTimer.singleShot(0, self._scroll_top)
        QTimer.singleShot(1000, self._scroll_top)

    def _scroll_top(self):
        self.search.setFocus()
        for area in self.findChildren(QScrollArea):
            area.verticalScrollBar().setValue(0)

    def _center_on_host(self):
        host = self.host
        try:
            self.move(host.frameGeometry().center() - self.rect().center())
        except Exception:  # noqa: BLE001, S110 - 没有宿主窗口时交给系统默认位置
            pass

    def _build_section(self, section):
        area = QScrollArea()
        area.setWidgetResizable(True)
        area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(0, 0, 4, 0)
        layout.setSpacing(10)
        area.setWidget(inner)
        self.stack.addWidget(area)
        section_id = section["id"]
        if section_id == "live":
            self._build_source_card(section_id, layout)
        if section_id == "accounts":
            self._build_netease_card(section_id, layout)
        for group in settings_catalog.GROUPS:
            if group["section"] == section_id and group["keys"]:
                self._build_group(section_id, layout, group)
        if section_id == "reply":
            self._build_cache_card(section_id, layout)
        if section_id == "context":
            self.context_note = QLabel()
            self.context_note.setObjectName("desc")
            self.context_note.setWordWrap(True)
            layout.addWidget(self.context_note)
            self._refresh_context_note()
        if section_id == "system":
            self._build_system_card(section_id, layout)
        if section_id == "input":
            self._build_asr_matrix_card(section_id, layout)
        layout.addStretch(1)

    def _build_group(self, section_id, layout, group):
        frame, grid = make_card(group["title"], group["hint"])
        layout.addWidget(frame)
        self._cards.append((section_id, frame, group["keys"]))
        for row, key in enumerate(group["keys"]):
            label = QLabel(label_for(key) + "：")
            label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            self._labels[key] = label
            grid.addWidget(label, row, 0)
            grid.addWidget(self._make_control(key), row, 1)
        if section_id == "input" and group["title"] == "电脑声音":
            self.asr_param_note = QLabel("")
            self.asr_param_note.setObjectName("desc")
            self.asr_param_note.setWordWrap(True)
            grid.addWidget(self.asr_param_note, len(group["keys"]), 0, 1, 2)
        if section_id == "reply" and "chat.min_gap" in group["keys"]:
            self.rhythm_note = QLabel("")
            self.rhythm_note.setObjectName("desc")
            self.rhythm_note.setWordWrap(True)
            grid.addWidget(self.rhythm_note, len(group["keys"]), 0, 1, 2)
        self._sync_visibility()

    def _make_control(self, key):
        spec = settings.SCHEMA[key]
        value = self.session.get(key)
        if spec["type"] is bool:
            widget = ToggleSwitch(bool(value), on_change=lambda on, k=key: self._set(k, on))
        elif key == "mic.device":
            widget = self._device_choices(key, value)
        elif key == "desktop.app":
            widget = self._app_choices(value)
        elif spec["type"] is str and (spec.get("choices") or key in ("voice.asr_service", "desktop.asr_service")):
            if key in ("voice.asr_service", "desktop.asr_service"):
                widget = ServiceCombo(about_to_show=lambda k=key: self._probe_service_combo(k))
            elif key in ("voice.asr_vendor", "desktop.asr_vendor"):
                widget = ServiceCombo(about_to_show=lambda k=key: self._probe_vendor_combo(k))
            else:
                widget = NoWheelCombo()
            choices = self._choices_for(key, spec)
            if key in ("voice.asr_service", "desktop.asr_service"):
                chosen = self._fill_service_combo(widget, key, choices, value)
                if chosen != str(value or "auto"):
                    # 旧配置校正只记 pending：界面显示什么，保存后就是什么。
                    self.session.set(key, chosen)
                    self._corrected_keys.add(key)
            else:
                for data, title in choices:
                    widget.addItem(str(title), str(data))
                index = widget.findData(str(value))
                if index < 0 and value:
                    widget.addItem(f"{value}（当前）", str(value))
                    index = widget.count() - 1
                widget.setCurrentIndex(max(index, 0))
                if key == "desktop.asr_vendor":
                    self._apply_vendor_availability(widget, key)
            install_rounded_popup(widget)
            widget.currentIndexChanged.connect(lambda _i, k=key, w=widget: self._set(k, str(w.currentData() or "")))
            if key in ("voice.asr_vendor", "voice.asr_mode", "desktop.asr_vendor"):
                widget.currentIndexChanged.connect(lambda *_args, k=key: self._rebuild_service(k))
            if key == "voice.asr_mode":
                widget.currentIndexChanged.connect(
                    lambda *_args: self._reset_vendor_probe("voice.asr_vendor"))
        elif spec["type"] is str:
            widget = QLineEdit(str(value or ""))
            if spec.get("secret"):
                widget.setEchoMode(QLineEdit.Password)
                action = widget.addAction(eye_icon(open_eye=False), QLineEdit.TrailingPosition)

                def toggle(checked=False, w=widget, a=action):
                    plain = w.echoMode() == QLineEdit.Password
                    w.setEchoMode(QLineEdit.Normal if plain else QLineEdit.Password)
                    a.setIcon(eye_icon(open_eye=plain))

                action.triggered.connect(toggle)
            hint = str(spec.get("hint") or "")
            widget.setPlaceholderText(hint)
            widget.setToolTip(hint)
            widget.textChanged.connect(lambda text, k=key: self._set(k, text.strip()))
        else:
            widget = Stepper(key, self._set,
                             on_invalid=lambda message, k=key: self._invalid_value(k, message))
        widget.setToolTip(str(spec.get("hint") or label_for(key)))
        self._controls[key] = widget
        if key in ("voice.asr_vendor", "desktop.asr_vendor"):
            self._refresh_vendor_items(key)
        elif key in ("voice.asr_service", "desktop.asr_service"):
            self._bind_service_route(key)
            self._refresh_service_items_for_key(key)
        if key.startswith("path."):
            picker = standard_button("选择…", width=72)
            picker.clicked.connect(lambda _checked=False, k=key, w=widget: self._pick_path(k, w))
            container = QWidget()
            row = QHBoxLayout(container)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(8)
            row.addWidget(widget, 1)
            row.addWidget(picker)
            return container
        return widget

    @staticmethod
    def _item_enabled(combo, index: int) -> bool:
        item = combo.model().item(index) if index >= 0 else None
        return bool(item is not None and item.isEnabled())

    def _service_route(self, key: str) -> tuple[str, str, bool]:
        if key == "desktop.asr_service":
            return (str(self.session.get("desktop.asr_vendor") or ""),
                    "stream", True)
        return (str(self.session.get("voice.asr_vendor") or ""),
                str(self.session.get("voice.asr_mode") or "stream"), False)

    def _route_table(self, vendor: str, mode: str, require_continuous: bool) -> dict:
        route = (str(vendor or ""), str(mode or "stream"), bool(require_continuous))
        table = self._asr_routes.get(route)
        if not isinstance(table, dict):
            table = {}
            self._asr_routes[route] = table
        return table

    def _bind_service_route(self, key: str):
        vendor, mode, require_continuous = self._service_route(key)
        if not vendor:
            self._asr_probe[key] = {}
            return "", mode, require_continuous, {}
        table = self._route_table(vendor, mode, require_continuous)
        self._asr_probe[key] = table
        return vendor, mode, require_continuous, table

    def _fill_service_combo(self, combo, key, choices, current) -> str:
        vendor, mode, require_continuous = self._service_route(key)
        chosen = fill_service_combo(combo, choices, current, vendor, mode,
                                    require_continuous)
        self._bind_service_route(key)
        return chosen

    def _vendor_route(self, key: str) -> tuple[str, bool]:
        if key == "desktop.asr_vendor":
            return "stream", True
        return str(self.session.get("voice.asr_mode") or "stream"), False

    def _refresh_vendor_items(self, key: str) -> None:
        combo = self._controls.get(key)
        if combo is None:
            return
        mode, require_continuous = self._vendor_route(key)
        if self._asr_vendor_inflight.get(key):
            set_vendor_items_pending(combo)
            return
        tables = {vendor: self._asr_routes.get((vendor, mode, require_continuous), {})
                  for vendor in VENDOR_PROBE_ORDER}
        apply_vendor_probe_items(combo, mode, require_continuous, tables,
                                 self._asr_vendor_errors.get(key, {}))

    def _refresh_all_vendor_items(self) -> None:
        for key in ("voice.asr_vendor", "desktop.asr_vendor"):
            self._refresh_vendor_items(key)

    def _refresh_service_items_for_key(self, key: str) -> None:
        combo = self._controls.get(key)
        if combo is None:
            return
        vendor, mode, require_continuous, table = self._bind_service_route(key)
        if not vendor:
            return
        if self._asr_probe_inflight.get(key):
            set_service_items_pending(combo, True)
            return
        apply_service_probe_items(combo, vendor, mode, require_continuous,
                                  table, self._asr_authorization)

    def _probe_service_combo(self, key: str) -> None:
        """每次展开都重新探测；同一路还在飞时不重复发请求。"""
        if self._closed:
            return
        combo = self._controls.get(key)
        if combo is None or self._asr_probe_inflight.get(key):
            return
        vendor, mode, require_continuous, _table = self._bind_service_route(key)
        if not vendor:
            return
        services = [item["key"] for item in asr_matrix.services(vendor, mode)]
        if not services:
            return
        generation = int(self._asr_probe_gen.get(key, 0)) + 1
        self._asr_probe_gen[key] = generation
        self._asr_probe_inflight[key] = generation
        set_service_items_pending(combo, True)
        payload = {"vendor": vendor, "mode": mode, "services": services,
                   "require_continuous": bool(require_continuous)}

        def work():
            return post_json(state.QUEUE + "/asr/probe", payload)

        def done(result, error):
            self._finish_service_probe(key, generation, vendor, mode,
                                       require_continuous, services, result, error)

        self.host._run_bg(work, done)

    def _finish_service_probe(self, key: str, generation: int, vendor: str,
                              mode: str, require_continuous: bool,
                              services: list, result, error) -> None:
        if self._closed or self._asr_probe_inflight.get(key) != generation:
            return
        self._asr_probe_inflight.pop(key, None)
        combo = self._controls.get(key)
        if combo is None:
            return
        try:
            rows = parse_probe_results(result, services) if error is None else {}
            if error is not None:
                notice = f"识别服务探测失败：{str(error)[:80]}"
            elif not isinstance(result, dict):
                notice = "识别服务探测失败：中台没有返回实时状态"
            elif result.get("ok") is False:
                detail = str(result.get("error") or result.get("reason") or "").strip()
                notice = ("识别服务探测失败："
                          + (detail[:80] or "中台没有返回实时状态"))
            elif not rows:
                notice = "识别服务探测返回空结果"
            else:
                notice = ""
            table = self._route_table(vendor, mode, require_continuous)
            self._asr_probe[key] = table
            if notice:
                self._asr_probe_notices[key] = (
                    notice + "；保留上次可用状态，不代表当前可用，重新展开可重试")
            else:
                table.update(rows)
                self._asr_probe_notices.pop(key, None)
            apply_service_probe_items(combo, vendor, mode, require_continuous,
                                      table, self._asr_authorization)
            self._refresh_all_vendor_items()
            self._refresh_dirty()
        except RuntimeError:
            # 窗口已销毁：后台结果直接丢弃，不能访问已释放的控件。
            return

    def _reset_service_probe(self, key: str) -> None:
        self._asr_probe_inflight.pop(key, None)
        self._asr_probe_gen[key] = int(self._asr_probe_gen.get(key, 0)) + 1
        self._asr_probe_notices.pop(key, None)
        self._bind_service_route(key)
        if getattr(self, "dirty", None) is not None:
            self._refresh_dirty()

    def _probe_vendor_combo(self, key: str) -> None:
        """展开厂商下拉时并发探测三家；同一路在飞时不重复请求。"""
        if self._closed or self._asr_vendor_inflight.get(key):
            return
        combo = self._controls.get(key)
        if combo is None:
            return
        mode, require_continuous = self._vendor_route(key)
        payloads = vendor_probe_payloads(VENDOR_PROBE_ORDER, mode, require_continuous)
        if not payloads:
            return
        generation = int(self._asr_vendor_gen.get(key, 0)) + 1
        self._asr_vendor_gen[key] = generation
        self._asr_vendor_inflight[key] = generation
        set_vendor_items_pending(combo)

        def work():
            return run_vendor_probes(post_json, payloads)

        def done(result, error):
            self._finish_vendor_probe(key, generation, mode, require_continuous,
                                      payloads, result, error)

        self.host._run_bg(work, done)

    def _finish_vendor_probe(self, key: str, generation: int, mode: str,
                             require_continuous: bool, payloads: list,
                             result, error) -> None:
        if self._closed or self._asr_vendor_inflight.get(key) != generation:
            return
        self._asr_vendor_inflight.pop(key, None)
        combo = self._controls.get(key)
        if combo is None:
            return
        try:
            responses = result.get("results") if isinstance(result, dict) else {}
            errors = result.get("errors") if isinstance(result, dict) else {}
            if not isinstance(responses, dict):
                responses = {}
            if not isinstance(errors, dict):
                errors = {}
            if error is not None:
                responses = {}
                errors = {vendor: error for vendor, _payload in payloads}
            failures = {}
            error_map = self._asr_vendor_errors.setdefault(key, {})
            for vendor, payload in payloads:
                services = payload.get("services") or []
                response = responses.get(vendor)
                call_error = errors.get(vendor)
                notice = ""
                if call_error is not None:
                    notice = str(call_error)[:80]
                elif not isinstance(response, dict):
                    notice = "中台没有返回实时状态"
                elif response.get("ok") is False:
                    detail = str(response.get("error") or response.get("reason") or "").strip()
                    notice = detail[:80] or "中台没有返回实时状态"
                else:
                    rows = parse_probe_results(response, services)
                    if not rows:
                        notice = "返回空结果"
                if notice:
                    failures[vendor] = notice
                    error_map[vendor] = notice
                else:
                    table = self._route_table(vendor, mode, require_continuous)
                    table.update(rows)
                    error_map.pop(vendor, None)
            if failures:
                parts = "；".join(f"{asr_matrix.vendor_label(vendor)}：{detail}"
                                  for vendor, detail in failures.items())
                self._asr_vendor_notices[key] = (
                    "厂商探测失败：" + parts
                    + "；保留上次可用状态，不代表当前可用，重新展开可重试")
            else:
                self._asr_vendor_notices.pop(key, None)
            self._refresh_vendor_items(key)
            probed = {vendor for vendor, _payload in payloads}
            for service_key in ("voice.asr_service", "desktop.asr_service"):
                vendor, service_mode, service_rc = self._service_route(service_key)
                if (vendor in probed and service_mode == mode
                        and service_rc == require_continuous):
                    self._refresh_service_items_for_key(service_key)
            self._refresh_dirty()
        except RuntimeError:
            return

    def _reset_vendor_probe(self, key: str) -> None:
        self._asr_vendor_inflight.pop(key, None)
        self._asr_vendor_gen[key] = int(self._asr_vendor_gen.get(key, 0)) + 1
        self._asr_vendor_errors.pop(key, None)
        self._asr_vendor_notices.pop(key, None)
        self._refresh_vendor_items(key)
        if getattr(self, "dirty", None) is not None:
            self._refresh_dirty()

    def _apply_vendor_availability(self, combo, key: str) -> None:
        """电脑声音厂商必须至少有一个已接入的持续流式服务；不靠循环残留变量。"""
        for position in range(combo.count()):
            vendor = str(combo.itemData(position) or "")
            if not vendor:
                continue
            combo.model().item(position).setEnabled(
                bool(route_services(vendor, "stream", True)))
        if not self._item_enabled(combo, combo.currentIndex()):
            fallback = next((position for position in range(combo.count())
                             if self._item_enabled(combo, position)), 0)
            combo.setCurrentIndex(fallback)

    def _desktop_capability(self) -> dict:
        """当前电脑声音真正会用的持续流式服务；auto 取链里第一个已接入项。"""
        vendor = str(self.session.get("desktop.asr_vendor") or "")
        if not vendor:
            return {}
        available = {item["key"] for item in route_services(vendor, "stream", True)}
        service = str(self.session.get("desktop.asr_service") or "auto")
        if service not in available:
            service = next((key for key in asr_matrix.chain(vendor, "stream", "auto")
                            if key in available), "")
        if not service:
            return {}
        return asr_matrix.capability(service)

    def _set_row_visible(self, key: str, visible: bool) -> None:
        widget = self._controls.get(key)
        if widget is not None:
            widget.setVisible(bool(visible))
        label = self._labels.get(key)
        if label is not None:
            label.setVisible(bool(visible))

    def _sync_asr_param_visibility(self) -> None:
        cap = self._desktop_capability()
        endpoint = str(cap.get("endpoint") or "")
        visible = {
            "desktop.stt_end_window": endpoint == "end_window_size",
            "desktop.stt_vad_silence": endpoint == "vad_silence_time",
            "desktop.stt_max_speak": bool(cap.get("max_sentence")),
        }
        for key, show in visible.items():
            self._set_row_visible(key, show)
        if self.asr_param_note is None:
            return
        if any(visible.values()):
            note = ""
        elif cap and cap.get("mode") == "stream":
            note = "由服务端自动断句"
        elif cap:
            note = "该服务没有可调断句参数"
        else:
            note = "未选择可用的实时识别服务"
        self.asr_param_note.setText(note)
        self.asr_param_note.setVisible(bool(note))

    def _invalid_value(self, key: str, message: str) -> None:
        text = f"{label_for(key)}：{message}"
        dirty = getattr(self, "dirty", None)
        if dirty is not None:
            dirty.setText(text)

    def _pick_path(self, key, editor):
        file_keys = {"path.astrbot_exe", "path.python", "path.douyin_app",
                     "path.bilibili_app", "path.obs_exe"}
        if key in file_keys:
            chosen, _ = QFileDialog.getOpenFileName(
                self, "选择程序", editor.text().strip(), "程序 (*.exe *.lnk *.bat);;所有文件 (*)")
        else:
            chosen = QFileDialog.getExistingDirectory(self, "选择目录", editor.text().strip())
        if chosen:
            editor.setText(chosen)

    def _choices_for(self, key, spec):
        vendor = str(self.session.get("voice.asr_vendor" if key == "voice.asr_service" else "desktop.asr_vendor") or "")
        if key == "voice.asr_service":
            mode = str(self.session.get("voice.asr_mode") or "stream")
            return self.host._asr_service_choices(
                vendor, mode, authorization=self._asr_authorization)
        if key == "desktop.asr_service":
            return self.host._desktop_service_choices(
                vendor, authorization=self._asr_authorization)
        return list(spec.get("choices") or [])

    def _device_choices(self, key, current):
        combo = NoWheelCombo()
        combo.addItem("系统默认", "")
        try:
            import sounddevice as sd

            seen = set()
            for device in sd.query_devices():
                if int(device.get("max_input_channels") or 0) <= 0:
                    continue
                name = str(device.get("name") or "").strip()
                if name and name not in seen:
                    seen.add(name)
                    combo.addItem(name, name)
        except Exception as error:  # noqa: BLE001 - 设备不可枚举时仍保留系统默认项
            log.warning("[设置] 枚举麦克风失败：%s", error)
        index = combo.findData(current)
        if index < 0 and current:
            combo.addItem(str(current) + "（未连接）", current)
            index = combo.count() - 1
        combo.setCurrentIndex(max(index, 0))
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(14)
        install_rounded_popup(combo)
        combo.currentIndexChanged.connect(lambda _i, c=combo: self._set(key, str(c.currentData() or "")))
        return combo

    def _app_choices(self, current):
        combo = NoWheelCombo()
        combo.addItem("全部电脑声音", "")
        paths = {}
        try:
            from lib import ploopback

            for item in ploopback.list_apps():
                label = str(item.get("label") or item["name"])
                if item.get("audible"):
                    label += " · 正在出声"
                combo.addItem(label, item["name"])
                paths[item["name"]] = str(item.get("exe") or "")
        except Exception as error:  # noqa: BLE001 - 音频会话不可枚举时仍保留全部声音
            log.warning("[设置] 枚举电脑声音应用失败：%s", error)
        index = combo.findData(current)
        if index < 0 and current:
            combo.addItem(str(current) + "（当前未在出声）", current)
            index = combo.count() - 1
        combo.setCurrentIndex(max(index, 0))
        combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(14)
        install_rounded_popup(combo)

        def picked(_index, c=combo):
            name = str(c.currentData() or "")
            self._set("desktop.app", name)
            self.session.set("desktop.app_path", paths.get(name, ""))

        combo.currentIndexChanged.connect(picked)
        return combo

    def _rebuild_service(self, vendor_key):
        service_key = "desktop.asr_service" if vendor_key == "desktop.asr_vendor" else "voice.asr_service"
        combo = self._controls.get(service_key)
        if combo is None:
            return
        self._reset_service_probe(service_key)
        current = str(combo.currentData() or "auto")
        chosen = self._fill_service_combo(
            combo, service_key,
            self._choices_for(service_key, settings.SCHEMA[service_key]), current)
        vendor, mode, require_continuous = self._service_route(service_key)
        if route_available(vendor, mode, chosen, require_continuous):
            self._set(service_key, chosen)
        else:
            message = asr_route_error(
                "电脑声音" if require_continuous else "麦克风识别",
                vendor, mode, chosen, require_continuous)
            if message:
                self.dirty.setText(message)
        self._refresh_service_items_for_key(service_key)

    def _sync_visibility(self):
        self._sync_asr_param_visibility()
        if "llm.chat_provider" not in self._controls:
            return
        custom = str(self.session.get("llm.chat_provider") or "") == "custom"
        for key in ("llm.base_url", "llm.api_key", "llm.model"):
            widget = self._controls.get(key)
            label = self._labels.get(key)
            if widget is not None:
                widget.setVisible(custom)
            if label is not None:
                label.setVisible(custom)
        if "voice.asr_mode" in self._controls:
            visible = bool(str(self.session.get("voice.asr_vendor") or ""))
            self._controls["voice.asr_mode"].setVisible(visible)
            self._labels["voice.asr_mode"].setVisible(visible)
        if "chat.frequency" in self._controls:
            automatic = bool(self.session.get("chat.auto_frequency"))
            for key in ("chat.frequency", "voice.context_profile", *settings.CONTEXT_DERIVED_KEYS):
                widget = self._controls.get(key)
                if widget is not None:
                    widget.setEnabled(not automatic)

    def _set(self, key, value):
        if self._updating:
            return
        try:
            self.session.set(key, value)
        except ValueError as error:
            self.dirty.setText(str(error))
            return
        self._corrected_keys.discard(key)
        self._refresh_dirty()
        self._sync_visibility()
        rhythm_keys = {
            "chat.recall", "chat.frequency", "chat.auto_frequency", "chat.min_gap",
            "danmaku.reply_per_minute", "mic.reply_per_minute", "mic.reply_cooldown",
            "mic.reply_cap", "mic.burst_silence", "mic.max_span",
            "voice.context_profile", *settings.CONTEXT_DERIVED_KEYS,
        }
        if key in rhythm_keys:
            self._refresh_rhythm_note()
        if key in ("voice.context_profile", "chat.frequency", "chat.auto_frequency"):
            self._refresh_context_note()
            self._refresh_controls()
        elif key == "voice.latency_profile":
            self._refresh_controls()
        elif key in ("desktop.stt_end_window", "desktop.stt_vad_silence",
                     "desktop.stt_max_speak"):
            self._refresh_matrix_param_labels()

    def _refresh_controls(self):
        self._updating = True
        try:
            for key, widget in self._controls.items():
                value = self.session.get(key)
                if isinstance(widget, ToggleSwitch):
                    widget.setChecked(bool(value))
                elif isinstance(widget, Stepper):
                    widget.set_value(value)
                elif isinstance(widget, NoWheelCombo):
                    index = widget.findData(str(value))
                    if index >= 0:
                        widget.setCurrentIndex(index)
                elif isinstance(widget, QLineEdit):
                    widget.setText(str(value or ""))
        finally:
            self._updating = False
        self._sync_visibility()
        self._refresh_matrix_param_labels()
        self._refresh_dirty()
        self._sync_proactive_display()

    def _refresh_dirty(self):
        changed = set(self.session.changed_keys())
        count = len(changed) + int(self._source_changed())
        if count:
            text = f"{count} 项未保存"
            if self._corrected_keys & changed:
                text += "（旧识别服务已按当前界面校正）"
        else:
            text = "没有未保存改动"
        notices = [str(item) for item in self._asr_probe_notices.values() if item]
        notices += [str(item) for item in self._asr_vendor_notices.values() if item]
        if notices:
            text += "；" + "；".join(notices)
        self.dirty.setText(text)

    def _filter(self, text):
        query = str(text or "").strip().lower()
        first = None
        for section, frame, keys in self._cards:
            haystack = " ".join(label.text() for label in frame.findChildren(QLabel)).lower()
            haystack += " " + " ".join(keys).lower()
            visible = not query or query in haystack
            frame.setVisible(visible)
            if visible and first is None:
                first = section
        if query and first is not None:
            self._show_section(first)

    def _navigate(self, row):
        if 0 <= row < self.nav.count():
            self._show_section(str(self.nav.item(row).data(Qt.UserRole)))

    def _show_section(self, section_id):
        for index, section in enumerate(settings_catalog.SECTIONS):
            if section["id"] == section_id:
                self.stack.setCurrentIndex(index)
                self.nav.blockSignals(True)
                self.nav.setCurrentRow(index)
                self.nav.blockSignals(False)
                return

    def _reset_page(self):
        section = settings_catalog.SECTIONS[self.stack.currentIndex()]
        keys = [key for group in settings_catalog.GROUPS if group["section"] == section["id"] for key in group["keys"]]
        if not confirm_dialog(self, "恢复本页默认", f"将“{section['title']}”恢复为默认值，其它页不变。"):
            return
        self.session.reset(keys)
        self._refresh_controls()
        self._refresh_context_note()

    def _source_changed(self):
        if not self._source_touched:
            return False
        current = self._source_payload()
        return any(current[key] != self._source_origin.get(key, "") for key in current)

    def _source_payload(self):
        return {"mode": str(self.mode.currentData() or "douyin"),
                "douyin_room": self.douyin_room.text().strip(),
                "bilibili_room": self.bili_room.text().strip()}

    def _build_source_card(self, section_id, layout):
        frame, grid = make_card("直播间", "选择平台和房间号；采集状态与登录分开显示。")
        layout.addWidget(frame)
        self._cards.append((section_id, frame, ("直播模式", "房间号", "Cookie")))
        self.mode = NoWheelCombo()
        for title, value in (("只播抖音", "douyin"), ("只播 B 站", "bilibili"), ("双平台同时", "both")):
            self.mode.addItem(title, value)
        install_rounded_popup(self.mode)
        self.douyin_room = QLineEdit()
        self.bili_room = QLineEdit()
        self.douyin_room.setPlaceholderText("抖音房间号")
        self.bili_room.setPlaceholderText("B站房间号")
        for row, (title, widget) in enumerate((("直播模式", self.mode), ("抖音房间号", self.douyin_room), ("B站房间号", self.bili_room))):
            grid.addWidget(QLabel(title + "："), row, 0)
            grid.addWidget(widget, row, 1)
        self.capture_label = QLabel("采集状态读取中…")
        self.capture_label.setObjectName("desc")
        self.capture_label.setWordWrap(True)
        grid.addWidget(self.capture_label, 3, 0, 1, 2)
        buttons = QHBoxLayout()
        for text, slot in (("上传 Cookie", self._upload_cookie), ("退出登录", self._logout_cookie), ("重新连接", self._reconnect_capture)):
            button = QPushButton(text)
            button.clicked.connect(slot)
            if text == "重新连接":
                self.reconnect_button = button
            buttons.addWidget(button)
        grid.addLayout(buttons, 4, 0, 1, 2)
        self.mode.currentIndexChanged.connect(self._source_changed_event)
        self.douyin_room.textChanged.connect(self._source_changed_event)
        self.bili_room.textChanged.connect(self._source_changed_event)
        self._sync_room_enabled()

    def _source_changed_event(self, *_args):
        self._source_touched = True
        self._sync_room_enabled()
        self._refresh_dirty()

    def _sync_room_enabled(self):
        mode = str(self.mode.currentData() or "douyin")
        self.douyin_room.setEnabled(mode in ("douyin", "both"))
        self.bili_room.setEnabled(mode in ("bilibili", "both"))

    def _refresh_source(self):
        def done(result, error):
            if error is not None or not result:
                return
            self._source_origin = {"mode": str(result.get("mode") or "douyin"),
                                   "douyin_room": str(result.get("douyin_room") or ""),
                                   "bilibili_room": str(result.get("bilibili_room") or "")}
            if not self._source_touched:
                self.mode.setCurrentIndex(max(self.mode.findData(self._source_origin["mode"]), 0))
                self.douyin_room.setText(self._source_origin["douyin_room"])
                self.bili_room.setText(self._source_origin["bilibili_room"])
                self._sync_room_enabled()

        self._run_bg(lambda: get_json(state.QUEUE + "/live/source"), done)

    def _refresh_capture(self):
        def done(result, error):
            if error is not None or not result:
                self.capture_label.setText("采集状态：中台没响应")
                return
            bits = []
            for key, title in (("douyin", "抖音"), ("bilibili", "B站")):
                row = (result.get("captures") or {}).get(key) or {}
                if key == "douyin":
                    if row.get("connected"):
                        bits.append(f"抖音已连接（pid {row.get('pid') or '?'}）")
                    elif row.get("alive"):
                        phase = {"starting": "连接中", "reconnecting": "重连中",
                                 "hung": "连接卡住", "error": "连接异常"}.get(row.get("phase"), "未连接")
                        detail = str(row.get("last_error") or "").strip()
                        bits.append(f"抖音{phase}" + (f"：{detail[:60]}" if detail else ""))
                    else:
                        bits.append("抖音未采集")
                elif row.get("alive"):
                    bits.append(f"{title}进程在线（pid {row.get('pid') or '?'}）")
                else:
                    bits.append(f"{title}未采集")
            self.capture_label.setText("；".join(bits))

        self._run_bg(lambda: get_json(state.QUEUE + "/capture/state"), done)

    def _upload_cookie(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择 Cookie JSON", "", "JSON 文件 (*.json);;所有文件 (*)")
        if not path:
            return
        try:
            with open(path, encoding="utf-8-sig") as handle:
                raw = handle.read()
        except OSError as error:
            self.capture_label.setText(f"读取 Cookie 失败：{error}")
            return
        self.capture_label.setText("正在验证并登录…")

        def done(result, error):
            data = result if isinstance(result, dict) else {}
            if error is not None or not data.get("ok"):
                self.capture_label.setText("登录失败：" + str(data.get("error") or error or "Cookie 无效")[:80])
            else:
                self.capture_label.setText(f"已登录：{data.get('nickname') or '当前账号'}")
            self._refresh_capture()

        self._run_bg(lambda: post_json(state.QUEUE + "/capture/login", {"raw": raw}), done)

    def _logout_cookie(self):
        def done(result, error):
            self.capture_label.setText("已退出登录" if not error else f"退出失败：{error}")
            self._refresh_capture()

        self._run_bg(lambda: post_json(state.QUEUE + "/capture/logout", {}), done)

    def _reconnect_capture(self):
        self.capture_label.setText("正在重新连接…")
        self.reconnect_button.setEnabled(False)
        mode = str(self.mode.currentData() or "douyin")
        keys = ("douyin", "bilibili") if mode == "both" else (mode,)

        def work():
            result = {}
            for key in keys:
                result = post_json(state.QUEUE + "/capture/restart", {"key": key})
            return result

        def done(result, error):
            self.reconnect_button.setEnabled(True)
            data = result if isinstance(result, dict) else {}
            if error is not None:
                self.capture_label.setText(f"重连失败：{error}")
            elif not data.get("ok"):
                self.capture_label.setText("重连未完成：" + str(data.get("error") or data.get("phase") or "尚未连接")[:80])
            else:
                self.capture_label.setText("重连完成，正在读取真实状态…")
            self._refresh_capture()

        self._run_bg(work, done)

    def _build_cache_card(self, section_id, layout):
        frame, grid = make_card("缓存清理", "普通歌曲与翻唱分开清理；播放或翻唱准备期间不可清理。")
        layout.addWidget(frame)
        self._cards.append((section_id, frame, ("缓存", "清理", "普通歌曲", "翻唱歌曲")))
        self.cache_label = QLabel("缓存统计读取中…")
        self.cache_label.setObjectName("desc")
        self.cache_label.setWordWrap(True)
        grid.addWidget(self.cache_label, 0, 0, 1, 2)
        buttons = QHBoxLayout()
        self.cache_songs_button = standard_button("清理普通歌曲缓存")
        self.cache_songs_button.clicked.connect(lambda: self._clear_cache("songs"))
        self.cache_covers_button = standard_button("清理翻唱歌曲缓存")
        self.cache_covers_button.clicked.connect(lambda: self._clear_cache("covers"))
        buttons.addWidget(self.cache_songs_button)
        buttons.addWidget(self.cache_covers_button)
        grid.addLayout(buttons, 1, 0, 1, 2)

    def _refresh_cache(self):
        def done(result, error):
            data = result if isinstance(result, dict) else {}
            if error is not None or not data.get("ok"):
                self.cache_label.setText("缓存统计读取失败")
                return
            songs, covers = data.get("songs") or {}, data.get("covers") or {}
            note = str(getattr(self, "cache_note", "") or "")
            self.cache_label.setText(
                f"普通歌曲：{songs.get('count', 0)} 个 / {songs.get('mb', 0)} MB；"
                f"翻唱歌曲：{covers.get('count', 0)} 个 / {covers.get('mb', 0)} MB"
                + (f"；{note}" if note else ""))

        self._run_bg(lambda: get_json(state.QUEUE + "/cache/stats"), done)

    def _clear_cache(self, kind):
        self.cache_songs_button.setEnabled(False)
        self.cache_covers_button.setEnabled(False)
        self.cache_note = ""
        self.cache_label.setText("正在清理缓存…")

        def done(result, error):
            self.cache_songs_button.setEnabled(True)
            self.cache_covers_button.setEnabled(True)
            data = result if isinstance(result, dict) else {}
            if error is not None:
                self.cache_note = _cache_error_text(error)
            elif not data.get("ok"):
                self.cache_note = str(data.get("error") or "清理未完成")[:160]
            else:
                freed = int(data.get("freed_bytes") or 0) / 1048576
                self.cache_note = f"本次清理 {int(data.get('cleared') or 0)} 个文件，释放 {freed:.2f} MB"
            self._refresh_cache()

        self._run_bg(lambda: post_json(state.QUEUE + "/cache/clear", {"kind": kind}), done)

    def _build_netease_card(self, section_id, layout):
        frame, grid = make_card("音乐平台", "网易云登录状态；扫码登录在背景歌单入口发起。")
        layout.addWidget(frame)
        self._cards.append((section_id, frame, ("网易云", "登录")))
        self.netease_label = QLabel("登录状态读取中…")
        self.netease_label.setObjectName("desc")
        grid.addWidget(self.netease_label, 0, 0, 1, 2)
        logout = QPushButton("退出网易云登录")
        logout.clicked.connect(self._netease_logout)
        grid.addWidget(logout, 1, 0, 1, 2)

    def _refresh_netease(self):
        def done(result, error):
            if error is not None or not result:
                self.netease_label.setText("登录状态：中台没响应")
            elif result.get("logged_in"):
                self.netease_label.setText("已登录：" + str(result.get("nickname") or result.get("uid") or "当前账号"))
            else:
                self.netease_label.setText("未登录：在背景歌单入口扫码登录")

        self._run_bg(lambda: get_json(state.QUEUE + "/netease/status"), done)

    def _netease_logout(self):
        def done(result, error):
            if error is not None:
                self.netease_label.setText(f"退出失败：{error}")
            self._refresh_netease()

        self._run_bg(lambda: post_json(state.QUEUE + "/netease/logout", {}), done)

    def _build_system_card(self, section_id, layout):
        frame, grid = make_card("启动、外观与更新", "主题和首次向导与设置共用同一套窗口规范。")
        layout.addWidget(frame)
        self._cards.append((section_id, frame, ("主题", "向导", "更新", "开机自启")))
        grid.addWidget(QLabel("开机自启："), 0, 0)
        grid.addWidget(ToggleSwitch(load_autostart(), on_change=lambda on: set_autostart(bool(on))), 0, 1)
        theme = QPushButton("主题与外观")
        theme.clicked.connect(self._open_theme)
        grid.addWidget(theme, 1, 0, 1, 2)
        wizard = QPushButton("重新打开首次向导")
        wizard.clicked.connect(self._open_wizard)
        grid.addWidget(wizard, 2, 0, 1, 2)
        self.update_button = QPushButton("检查更新")
        self.update_button.clicked.connect(self._check_update)
        grid.addWidget(self.update_button, 3, 0, 1, 2)
        self.update_hint = QLabel(f"当前版本 {version.version()}")
        self.update_hint.setObjectName("desc")
        grid.addWidget(self.update_hint, 4, 0, 1, 2)

    def _build_asr_matrix_card(self, section_id, layout):
        from lib import asr_matrix

        frame, grid = make_card(
            "识别能力矩阵",
            "协议能力、代码接入、密钥名称与实际运行状态分开显示；密钥只显示名称，不显示值。"
            "未接入=代码未实现；仅整段=不支持持续流式；展开厂商/服务下拉时按 /asr/probe 的 allowed 刷新可选状态。")
        layout.addWidget(frame)
        self.matrix_card = frame
        self._cards.append((section_id, frame, ("识别能力", "矩阵", "授权", "运行状态")))
        content = QWidget()
        table = QGridLayout(content)
        table.setContentsMargins(0, 0, 0, 0)
        table.setHorizontalSpacing(8)
        table.setVerticalSpacing(4)
        headers = ("服务", "模式", "接入", "协议", "授权", "运行")
        for column, title in enumerate(headers):
            label = QLabel(title)
            label.setObjectName("desc")
            label.setWordWrap(True)
            label.setAlignment((Qt.AlignLeft if column == 0 else Qt.AlignRight)
                               | Qt.AlignVCenter)
            label.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            table.addWidget(label, 0, column)
        for index, item in enumerate(asr_matrix.runtime_rows({})):
            top_row = 1 + index * 2
            bottom_row = top_row + 1
            name = QLabel(f"{asr_matrix.vendor_label(item['vendor'])} · {item['name']}")
            name.setObjectName("desc")
            name.setWordWrap(True)
            name.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            cells = {
                "name": name,
                "mode": QLabel("实时" if item["mode"] == "stream" else "文件"),
                "wired": QLabel("已接入" if item["wired"] else "未接入"),
                "protocol": QLabel(self._matrix_protocol(item)),
                "authorization": QLabel(item["authorization"]),
                "runtime": QLabel(self._matrix_runtime(item)),
            }
            table.addWidget(cells["name"], top_row, 0)
            for column, field in enumerate(
                    ("mode", "wired", "protocol", "authorization", "runtime"), start=1):
                cell = cells[field]
                cell.setObjectName("desc")
                cell.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                cell.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Preferred)
                table.addWidget(cell, top_row, column)
            cells["endpoint"] = QLabel("断句：" + self._matrix_endpoint(item))
            cells["max_sentence"] = QLabel("最长一句：" + self._matrix_max_sentence(item))
            cells["keys"] = QLabel("密钥：" + (" / ".join(item["keys"]) or "—"))
            bottom = QWidget()
            bottom_box = QHBoxLayout(bottom)
            bottom_box.setContentsMargins(0, 0, 0, 0)
            bottom_box.setSpacing(12)
            for field in ("endpoint", "max_sentence", "keys"):
                cell = cells[field]
                cell.setObjectName("desc")
                cell.setWordWrap(True)
                cell.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
                bottom_box.addWidget(cell, 1)
            table.addWidget(bottom, bottom_row, 0, 1, len(headers))
            self.matrix_rows[item["service"]] = cells
        for column, width in enumerate((150, 40, 54, 72, 50, 92)):
            table.setColumnMinimumWidth(column, width)
        table.setColumnStretch(0, 2)
        table.setColumnStretch(3, 1)
        table.setColumnStretch(5, 1)
        self.matrix_state_label = QLabel("识别状态读取中…")
        self.matrix_state_label.setObjectName("desc")
        self.matrix_state_label.setWordWrap(True)
        table.addWidget(self.matrix_state_label, 1 + len(self.matrix_rows) * 2,
                        0, 1, len(headers))
        grid.addWidget(content, 0, 0, 1, 2)

    @staticmethod
    def _matrix_protocol(item: dict) -> str:
        if item.get("continuous"):
            return "持续 PCM"
        transport = str(item.get("transport") or "")
        return {"stream": "单次流式", "ws_once": "单次会话",
                "file": "文件上传"}.get(transport, "未知协议")

    def _desktop_endpoint_current(self, endpoint: str):
        key = {"end_window_size": "desktop.stt_end_window",
               "vad_silence_time": "desktop.stt_vad_silence"}.get(endpoint)
        return int(self.session.get(key)) if key else None

    def _desktop_max_current(self, max_sentence: str):
        key = {"max_speak_time": "desktop.stt_max_speak"}.get(max_sentence)
        return int(self.session.get(key)) if key else None

    def _matrix_endpoint(self, item: dict) -> str:
        endpoint = str(item.get("endpoint") or "")
        if not endpoint:
            return "服务端自动" if item.get("mode") == "stream" else "—"
        parts = [endpoint]
        effective = item.get("endpoint_effective_ms")
        default = item.get("endpoint_default_ms")
        if effective is not None:
            parts.append(f"生效 {effective} 毫秒")
        elif default is not None:
            parts.append(f"协议默认 {default} 毫秒")
        current = self._desktop_endpoint_current(endpoint)
        if current is not None:
            parts.append(f"桌面当前 {current} 毫秒")
        return " · ".join(parts)

    def _matrix_max_sentence(self, item: dict) -> str:
        max_sentence = str(item.get("max_sentence") or "")
        if not max_sentence:
            return "服务端自动" if item.get("mode") == "stream" else "—"
        parts = [max_sentence]
        effective = item.get("max_sentence_effective_ms")
        default = item.get("max_sentence_default_ms")
        if effective is not None:
            parts.append(f"生效 {effective} 毫秒")
        elif default is not None:
            parts.append(f"协议默认 {default} 毫秒")
        current = self._desktop_max_current(max_sentence)
        if current is not None:
            parts.append(f"桌面当前 {current} 毫秒")
        return " · ".join(parts)

    @staticmethod
    def _matrix_runtime(item: dict) -> str:
        runtime = item.get("runtime") or {}
        parts = []
        if runtime.get("stream_active"):
            engine = str(runtime.get("stream_engine") or "").strip()
            parts.append("麦克风流式运行中" + (f" · {engine}" if engine else ""))
        if runtime.get("desktop_active"):
            engine = str(runtime.get("desktop_engine") or "").strip()
            parts.append("电脑声音运行中" + (f" · {engine}" if engine else ""))
        if not parts and runtime.get("last_used"):
            engine = str(runtime.get("engine") or "").strip()
            parts.append("上次使用" + (f" · {engine}" if engine else ""))
        return "；".join(parts) if parts else "未运行"

    @staticmethod
    def _asr_error_category(text: str, vendor: str) -> str:
        return asr_error_category(text, vendor)

    @classmethod
    def _asr_state_partial_warnings(cls, result: dict) -> list[str]:
        parts = []
        if not isinstance(result, dict):
            return parts
        selfcheck = str(result.get("selfcheck_error") or "").strip()
        if selfcheck:
            parts.append("自检 · 读取失败 · " + selfcheck[:160])
        desktop = result.get("desktop") if isinstance(result.get("desktop"), dict) else {}
        runtime_error = str(desktop.get("runtime_error") or "").strip()
        if runtime_error:
            parts.append("电脑声音 · 读取失败 · " + runtime_error[:160])
        dvendor = str(desktop.get("provider") or "")
        dtexts = []
        for value in (desktop.get("reason"), desktop.get("last_error_hint")):
            text = str(value or "").strip()
            if text and text not in dtexts:
                dtexts.append(text)
        if dtexts:
            text = "；".join(dtexts)
            prefix = "电脑声音" + (f" · {asr_matrix.vendor_label(dvendor)}" if dvendor else "")
            parts.append(f"{prefix} · {cls._asr_error_category(text, dvendor)} · {text[:180]}")
        return parts

    @classmethod
    def _asr_state_error_text(cls, result, error) -> str:
        if error is not None:
            return "识别状态读取失败：" + str(error)[:80]
        if not isinstance(result, dict) or not result:
            return "识别状态读取失败：中台返回空状态"
        parts = []
        asr = result.get("asr") if isinstance(result.get("asr"), dict) else {}
        vendor = str(asr.get("vendor") or "")
        texts = []
        for value in (result.get("reason"), result.get("stream_last_error_hint"),
                      result.get("error")):
            text = str(value or "").strip()
            if text and text not in texts:
                texts.append(text)
        if texts:
            text = "；".join(texts)
            prefix = "麦克风" + (f" · {asr_matrix.vendor_label(vendor)}" if vendor else "")
            parts.append(f"{prefix} · {cls._asr_error_category(text, vendor)} · {text[:180]}")
        parts.extend(cls._asr_state_partial_warnings(result))
        if not parts:
            return "识别状态异常：中台未给出原因"
        return "识别状态异常：" + "；".join(parts)

    def _refresh_service_combo_titles(self) -> None:
        if self._closed:
            return
        auth = self._asr_authorization if isinstance(self._asr_authorization, dict) else {}
        routes = (
            ("voice.asr_service", "voice.asr_vendor", "voice.asr_mode", False),
            ("desktop.asr_service", "desktop.asr_vendor", "stream", True),
        )
        for key, vendor_key, mode_key, require_continuous in routes:
            combo = self._controls.get(key)
            if combo is None:
                continue
            vendor = str(self.session.get(vendor_key) or "")
            if not vendor:
                continue
            mode = "stream" if require_continuous else str(self.session.get(mode_key) or "stream")
            by_key = {item["key"]: item for item in asr_matrix.services(vendor, mode)}
            probe = self._asr_probe.get(key) if isinstance(self._asr_probe.get(key), dict) else {}
            for index in range(combo.count()):
                value = str(combo.itemData(index) or "")
                item = by_key.get(value)
                if item is None:
                    continue
                row = probe.get(value) if isinstance(probe.get(value), dict) else {}
                title = service_choice_title(
                    item, require_continuous, auth.get(value), row.get("status"))
                if combo.itemText(index) != title:
                    combo.setItemText(index, title)

    def _refresh_matrix_param_labels(self) -> None:
        if self._closed or not self.matrix_rows:
            return
        for item in asr_matrix.runtime_rows({}):
            cells = self.matrix_rows.get(item["service"])
            if not cells:
                continue
            cells["endpoint"].setText("断句：" + self._matrix_endpoint(item))
            cells["max_sentence"].setText("最长一句：" + self._matrix_max_sentence(item))

    def _refresh_asr_matrix(self):
        if self._closed or self.matrix_state_label is None:
            return
        self.matrix_state_label.setText("识别状态读取中…")

        def done(result, error):
            if self._closed:
                return
            try:
                if error is not None or not isinstance(result, dict) or not result:
                    self.matrix_state_label.setText(
                        self._asr_state_error_text(result, error))
                    return
                if result.get("ok") is False:
                    self.matrix_state_label.setText(
                        self._asr_state_error_text(result, None))
                    return
                auth = result.get("authorization")
                if isinstance(auth, dict):
                    self._asr_authorization = dict(auth)
                    self._refresh_service_combo_titles()
                warnings = self._asr_state_partial_warnings(result)
                if warnings:
                    self.matrix_state_label.setText(
                        "识别状态部分异常：" + "；".join(warnings))
                    return
                for item in asr_matrix.runtime_rows(result):
                    cells = self.matrix_rows.get(item["service"])
                    if not cells:
                        continue
                    cells["authorization"].setText(item["authorization"])
                    cells["runtime"].setText(self._matrix_runtime(item))
                self.matrix_state_label.setText("识别状态：已读取 /asr/state")
            except RuntimeError:
                # 窗口已销毁：后台结果直接丢弃，不能访问已释放的控件。
                return

        self.host._run_bg(lambda: get_json(state.QUEUE + "/asr/state"), done)

    def _open_secondary(self, callback):
        self.reject()
        if self._allow_close:
            QTimer.singleShot(0, callback)

    def _open_theme(self):
        self._open_secondary(self.host.open_theme_dialog)

    def _open_wizard(self):
        self._open_secondary(self.host.open_setup_wizard)

    def _check_update(self):
        self.update_button.setEnabled(False)
        self.update_hint.setText("正在检查更新…")

        def done(result, error):
            self.update_button.setEnabled(True)
            info = (result or {}).get("update") or {}
            if error is not None or not info.get("ok"):
                self.update_hint.setText("检查失败：" + str(info.get("error") or error or "中台没响应")[:60])
                return
            local, latest = str(info.get("local") or ""), str(info.get("latest") or "")
            if latest and latest != local:
                self.update_hint.setText(f"发现新版本 {latest}，再次点击开始更新")
                self.update_button.setText("立即更新")
                self.update_button.clicked.disconnect()
                self.update_button.clicked.connect(self._apply_update)
            else:
                self.update_hint.setText("已是最新版本")

        self._run_bg(lambda: post_json(state.QUEUE + "/app/version", {}), done)

    def _apply_update(self):
        self.update_button.setEnabled(False)
        self.update_hint.setText("正在更新…")

        def done(result, error):
            self.update_button.setEnabled(True)
            if error is not None or not (result or {}).get("ok"):
                self.update_hint.setText("更新失败：" + str((result or {}).get("error") or error or "中台没响应")[:60])
            else:
                self.update_hint.setText("已更新，重启控制台后生效")

        self._run_bg(lambda: post_json(state.QUEUE + "/app/update", {}), done)

    def _refresh_context_note(self):
        if not hasattr(self, "context_note"):
            return
        _state, text, _allowed = proactive_values(self.session.original | self.session.pending)
        self.context_note.setText(text)

    def _refresh_rhythm_note(self):
        note = getattr(self, "rhythm_note", None)
        if note is None:
            return
        _state, text, _allowed = proactive_values(self.session.original | self.session.pending)
        note.setText("当前实际：" + text)

    def _sync_proactive_display(self):
        """自动调频时显示 reply_performance 的实际档位，并让手动档位不可编辑。"""
        from lib import reply_performance

        values = self.session.original | self.session.pending
        state = reply_performance.effective(values)
        if bool(state.get("automatic")):
            frequency = self._controls.get("chat.frequency")
            if frequency is not None:
                index = frequency.findData(str(state.get("frequency") or ""))
                if index >= 0:
                    frequency.blockSignals(True)
                    frequency.setCurrentIndex(index)
                    frequency.blockSignals(False)
            profile = self._controls.get("voice.context_profile")
            if profile is not None:
                index = profile.findData(str(state.get("context_profile") or ""))
                if index >= 0:
                    profile.blockSignals(True)
                    profile.setCurrentIndex(index)
                    profile.blockSignals(False)
            for key in settings.CONTEXT_DERIVED_KEYS:
                widget = self._controls.get(key)
                value = state["context"].get(key)
                if isinstance(widget, Stepper) and value is not None:
                    widget.set_value(value)
        self._refresh_rhythm_note()

    def _current_asr_error(self) -> str:
        errors = [
            probe_route_error(
                "麦克风识别",
                str(self.session.get("voice.asr_vendor") or ""),
                str(self.session.get("voice.asr_mode") or "stream"),
                str(self.session.get("voice.asr_service") or "auto"), False,
                self._asr_probe.get("voice.asr_service")),
            probe_route_error(
                "电脑声音",
                str(self.session.get("desktop.asr_vendor") or ""),
                "stream",
                str(self.session.get("desktop.asr_service") or "auto"), True,
                self._asr_probe.get("desktop.asr_service")),
        ]
        return "；".join(error for error in errors if error)

    def _save(self, close: bool) -> bool:
        if str(self.session.get("llm.chat_provider") or "") == "custom":
            fields = [str(self.session.get(key) or "").strip()
                      for key in ("llm.base_url", "llm.api_key", "llm.model")]
            if not all(fields):
                self._show_section("reply")
                self.dirty.setText("自定义连接需要同时填写地址、API Key 和模型名")
                return False
        source_changed = self._source_changed()
        payload = self._source_payload()
        if source_changed:
            if payload["mode"] in ("douyin", "both") and not payload["douyin_room"]:
                self._show_section("live")
                self.dirty.setText("请先填写抖音房间号")
                return False
            if payload["mode"] in ("bilibili", "both") and not payload["bilibili_room"]:
                self._show_section("live")
                self.dirty.setText("请先填写 B站房间号")
                return False
        route_error = self._current_asr_error()
        if route_error:
            self._show_section("input")
            self.dirty.setText(route_error)
            return False
        try:
            changed = self.session.save()
        except (ValueError, KeyError) as error:
            self.dirty.setText(f"保存失败：{error}")
            return False
        self._corrected_keys.clear()
        for key in changed:
            log_action(f"设置 {key}={settings.log_value(key, settings.get(key))}", True)
        if changed:
            log_action("设置保存变更", True, "、".join(changed)[:120])
        result = {"ok": True}
        if not source_changed:
            self._source_origin = payload
            self._source_touched = False
            self._refresh_dirty()
            self.dirty.setText("已保存，后台正在同步" if changed else "设置已保存")
            if close:
                self._allow_close = True
                self.accept()
            self._sync_after_save(changed, payload, False)
            return True

        self.dirty.setText("本地设置已保存，直播源正在同步…")

        def on_done(error):
            if self._closed:
                return
            if error is not None:
                result["ok"] = False
                self._source_touched = True
                self._refresh_dirty()
                self.dirty.setText(
                    f"直播源保存失败：{str(error)[:60]}；本地设置已保存")
                return
            self._source_origin = payload
            self._source_touched = self._source_payload() != payload
            self._refresh_dirty()
            if self._source_touched:
                self.dirty.setText("直播源有新的修改，尚未保存")
                return
            self.dirty.setText("已保存")
            if close:
                self._allow_close = True
                self.accept()

        self._sync_after_save(changed, payload, True, on_done)
        return result["ok"]

    def _sync_real_switches(self, changed) -> None:
        for key, method in (("mic.enabled", "set_mic_enabled"),
                            ("voice.reply", "set_reply_voice"),
                            ("chat.recall", "set_chat_recall")):
            if key not in changed:
                continue
            fn = getattr(self.host, method, None)
            if not callable(fn):
                log.warning("[设置] 宿主缺少真实控制方法 %s", method)
                continue
            try:
                fn(bool(settings.get(key)))
            except Exception as error:  # noqa: BLE001 - 已保存，但必须显示实际控制失败
                log_action("设置真实启停", False, str(error)[:100])
                self.host.status.setText(
                    f"设置已保存，{settings.SCHEMA[key]['label']}操作失败：{str(error)[:50]}")

    def _sync_float_controls(self, changed):
        try:
            for key in ("ui.float_player", "ui.float_chat_mic", "ui.float_chat_live"):
                if key not in changed:
                    continue
                on = bool(settings.get(key))
                if key == "ui.float_player":
                    self.host._set_player_float(on)
                    actual = self.host._player_float_alive()
                else:
                    channel = "mic" if key == "ui.float_chat_mic" else "live"
                    self.host._set_chat_float(channel, on)
                    actual = self.host._chat_float_open(channel)
                if actual != on:
                    raise RuntimeError(f"{settings.SCHEMA[key]['label']}没有生效")
        except Exception as error:  # noqa: BLE001 - 设置已保存，但必须显示实际控制失败
            log_action("悬浮窗控制", False, str(error)[:100])
            self.host.status.setText(f"设置已保存，悬浮窗操作失败：{str(error)[:60]}")

    def _sync_after_save(self, changed, payload, source_changed, on_done=None):
        self._sync_real_switches(changed)
        self._sync_float_controls(changed)
        self.host._sync_panel_controls()
        self.host._sync_frequency_lock()
        self._refresh_matrix_param_labels()

        def work():
            reloaded = []
            if source_changed:
                result = post_json(state.QUEUE + "/live/source", payload)
                if isinstance(result, dict) and result.get("ok") is False:
                    raise RuntimeError(str(result.get("error") or "直播源保存失败"))
            post_json(state.QUEUE + "/app/config", {"set": {}})
            if any(key.startswith("desktop.") for key in changed):
                post_json(state.QUEUE + "/desktop/enable", {"on": bool(settings.get("desktop.enabled"))})
                reloaded.append("电脑声音")
            if any(key.startswith(("voice.mic_", "voice.asr_", "asr.")) or key == "mic.device" for key in changed):
                post_json(state.QUEUE + "/mic/reload", {})
                reloaded.append("麦克风识别")
            if "screen.enabled" in changed:
                post_json(state.QUEUE + "/screen/vision", {"on": bool(settings.get("screen.enabled"))})
                reloaded.append("屏幕识别")
            try:
                from lib import appconfig, llm_pick

                provider = str(settings.get("vision.provider") or "")
                if provider or "vision.provider" in changed:
                    conn = llm_pick.conn(provider, "vision")
                    if conn:
                        settings.update_many({"account.vision_base": conn["base"],
                                              "account.vision_key": conn["key"],
                                              "account.vision_model": conn["model"]})
                        appconfig.apply_to_files()
                        reloaded.append("识图模型")
            except Exception as error:  # noqa: BLE001 - 识图同步失败不阻断其它设置
                log.warning("[设置] 识图模型同步失败：%s", error)
            return reloaded

        def done(result, error):
            if error is not None:
                self.host.status.setText(f"设置已保存，后台同步失败：{str(error)[:50]}")
            elif result:
                self.host.status.setText("设置已保存，已热重载：" + "、".join(result))
            if any(key.startswith(("voice.asr_", "desktop.asr_", "desktop.stt_"))
                   for key in changed):
                self._refresh_asr_matrix()
            if on_done is not None:
                on_done(error)

        self._run_bg(work, done)

    def _run_bg(self, work, done=None):
        """后台结果回主线程时，设置窗口已关闭就丢弃，避免访问已删除控件。"""
        if self._closed:
            return

        def guarded(result, error):
            if self._closed:
                return
            if done is not None:
                done(result, error)

        self.host._run_bg(work, guarded)

    def _mark_closed(self):
        if self._closed:
            return
        self._closed = True
        for name in ("capture_timer", "asr_timer"):
            timer = getattr(self, name, None)
            if timer is not None:
                timer.stop()

    def done(self, result):
        self._mark_closed()
        super().done(result)

    def accept(self):
        self._mark_closed()
        super().accept()

    def reject(self):
        dirty = self.session.changed_keys() or self._source_changed()
        if not self._allow_close and dirty and not confirm_dialog(
                self, "放弃未保存改动", "还有设置没有保存，确定放弃并关闭吗？", accept_text="放弃并关闭"):
            return
        self._allow_close = True
        self._mark_closed()
        super().reject()
