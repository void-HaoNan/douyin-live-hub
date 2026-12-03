"""首次设置向导：四步完成真实配置，最后一次保存并同步。"""
from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

import console_state as state
from console_helpers import get_json, post_json
from console_settings import (
    VENDOR_PROBE_ORDER,
    ServiceCombo,
    Stepper,
    apply_service_probe_items,
    apply_vendor_probe_items,
    asr_route_error,
    fill_service_combo,
    parse_probe_results,
    proactive_values,
    probe_route_error,
    route_available,
    run_vendor_probes,
    set_service_items_pending,
    set_vendor_items_pending,
    vendor_probe_payloads,
)
from console_shell import (
    ThemeAwareDialog,
    confirm_dialog,
    dialog_header,
    make_card,
    standard_button,
)
from console_widgets import NoWheelCombo, ToggleSwitch, install_rounded_popup
from lib import asr_matrix, settings, theme
from lib.settings_session import SettingsSession

STEPS = ("直播源", "模型与识别", "回复体验", "检查并完成")


class SetupWizardDialog(ThemeAwareDialog):
    def __init__(self, parent, result=None, style: str = "", on_open_settings=None):
        super().__init__(parent)
        self.host = parent
        self._on_open_settings = on_open_settings
        self.session = SettingsSession()
        self._source_touched = False
        self._allow_close = False
        self._applying = False
        self._mic_reload_pending = False
        self._closed = False
        self._probe_results = {}
        self._probe_inflight = None
        self._probe_generation = 0
        self._asr_routes = {}
        self._vendor_errors = {}
        self._vendor_inflight = None
        self._vendor_generation = 0
        self._vendor_notice = ""
        self._service_notice = ""
        self._check_result = result or {}
        self.setWindowTitle("首次设置向导")
        self.setFixedSize(860, 620)
        self._center_on_host()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(18, 16, 18, 16)
        outer.setSpacing(12)
        outer.addLayout(dialog_header(self, "首次设置向导", "四步完成开播配置，最后统一应用"))
        body = QHBoxLayout()
        body.setSpacing(14)
        self.step_labels = []
        steps = QVBoxLayout()
        steps.setSpacing(6)
        for index, title in enumerate(STEPS):
            label = QLabel(f"{index + 1}. {title}")
            label.setMinimumWidth(118)
            self.step_labels.append(label)
            steps.addWidget(label)
        steps.addStretch(1)
        body.addLayout(steps)
        self.stack = QStackedWidget()
        body.addWidget(self.stack, 1)
        outer.addLayout(body, 1)

        self.stack.addWidget(self._source_page())
        self.stack.addWidget(self._model_page())
        self.stack.addWidget(self._experience_page())
        self.stack.addWidget(self._done_page())
        self.error = QLabel("")
        self.error.setObjectName("desc")
        self.error.setWordWrap(True)
        outer.addWidget(self.error)
        footer = QHBoxLayout()
        full = standard_button("完整设置")
        full.clicked.connect(self._open_settings)
        footer.addWidget(full)
        footer.addStretch(1)
        self.back = standard_button("上一步")
        self.back.clicked.connect(lambda: self._go(self.stack.currentIndex() - 1))
        self.next = standard_button("下一步", primary=True)
        self.next.clicked.connect(self._next_step)
        footer.addWidget(self.back)
        footer.addWidget(self.next)
        outer.addLayout(footer)
        self._go(0)
        self._load_source()
        self._run_check()

    def _center_on_host(self):
        try:
            self.move(self.host.frameGeometry().center() - self.rect().center())
        except Exception:  # noqa: BLE001, S110
            pass

    def _page(self, title, hint):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)
        frame, grid = make_card(title, hint)
        layout.addWidget(frame)
        layout.addStretch(1)
        return widget, grid

    def _combo(self, grid, row, title, key, choices, combo=None):
        grid.addWidget(QLabel(title + "："), row, 0)
        combo = combo or NoWheelCombo()
        for value, text in choices:
            combo.addItem(str(text), str(value))
        value = self.session.get(key)
        index = combo.findData(str(value))
        if index < 0 and value:
            combo.addItem(str(value), str(value))
            index = combo.count() - 1
        combo.setCurrentIndex(max(index, 0))
        install_rounded_popup(combo)
        combo.currentIndexChanged.connect(lambda _i, c=combo, k=key: self.session.set(k, str(c.currentData() or "")))
        grid.addWidget(combo, row, 1)
        return combo

    def _edit(self, grid, row, title, key=None, secret=False):
        grid.addWidget(QLabel(title + "："), row, 0)
        edit = QLineEdit(str(self.session.get(key) or "") if key else "")
        if secret:
            edit.setEchoMode(QLineEdit.Password)
        if key:
            edit.textChanged.connect(lambda text, k=key: self.session.set(k, text.strip()))
        grid.addWidget(edit, row, 1)
        return edit

    def _toggle(self, grid, row, title, key):
        grid.addWidget(QLabel(title + "："), row, 0)
        toggle = ToggleSwitch(bool(self.session.get(key)), on_change=lambda on, k=key: self.session.set(k, on))
        grid.addWidget(toggle, row, 1)
        return toggle

    def _stepper(self, grid, row, title, key):
        grid.addWidget(QLabel(title + "："), row, 0)

        def changed(k, value):
            self.session.set(k, value)
            self._refresh_experience_note()

        stepper = Stepper(key, changed, on_invalid=self._invalid_value)
        grid.addWidget(stepper, row, 1)
        return stepper

    def _invalid_value(self, message):
        self.error.setText(message)

    def _source_page(self):
        page, grid = self._page("先接入直播间", "选择平台并填写房间号，保存前不会重启采集。")
        self.mode = NoWheelCombo()
        for title, value in (("只播抖音", "douyin"), ("只播 B 站", "bilibili"), ("双平台同时", "both")):
            self.mode.addItem(title, value)
        install_rounded_popup(self.mode)
        grid.addWidget(QLabel("直播平台："), 0, 0)
        grid.addWidget(self.mode, 0, 1)
        self.douyin_room = self._edit(grid, 1, "抖音房间号")
        self.bili_room = self._edit(grid, 2, "B站房间号")
        self.mode.currentIndexChanged.connect(self._sync_rooms)
        self.douyin_room.textChanged.connect(self._source_changed)
        self.bili_room.textChanged.connect(self._source_changed)
        self.mode.currentIndexChanged.connect(self._source_changed)
        self._sync_rooms()
        note = QLabel("抖音 Cookie 可在开播与互动页上传；已有登录状态会继续沿用。")
        note.setObjectName("desc")
        note.setWordWrap(True)
        grid.addWidget(note, 3, 0, 1, 2)
        return page

    def _source_changed(self, *_args):
        self._source_touched = True
        self._sync_rooms()

    def _sync_rooms(self):
        mode = str(self.mode.currentData() or "douyin")
        self.douyin_room.setEnabled(mode in ("douyin", "both"))
        self.bili_room.setEnabled(mode in ("bilibili", "both"))

    def _model_page(self):
        page, grid = self._page("模型与语音识别", "默认沿用现有提供商；只有自定义连接时才填写 API。")
        self.model_provider = self._combo(grid, 0, "文字聊天模型", "llm.chat_provider", settings.SCHEMA["llm.chat_provider"]["choices"])
        self._custom_grid = grid
        self.custom_edits = [self._edit(grid, 1, "自定义接口地址", "llm.base_url"),
                             self._edit(grid, 2, "自定义 API Key", "llm.api_key", secret=True),
                             self._edit(grid, 3, "自定义模型名", "llm.model")]
        self.model_provider.currentIndexChanged.connect(self._sync_custom_fields)
        self._sync_custom_fields()
        self.asr_mode = self._combo(grid, 4, "识别模式", "voice.asr_mode", settings.SCHEMA["voice.asr_mode"]["choices"])
        self.vendor = self._combo(
            grid, 5, "识别厂商", "voice.asr_vendor",
            settings.SCHEMA["voice.asr_vendor"]["choices"],
            combo=ServiceCombo(about_to_show=self._probe_vendor))
        self.service = self._combo(
            grid, 6, "识别服务", "voice.asr_service",
            self.host._asr_service_choices(str(self.session.get("voice.asr_vendor") or "")),
            combo=ServiceCombo(about_to_show=self._probe_service))
        self.vendor.currentIndexChanged.connect(self._rebuild_service)
        self.asr_mode.currentIndexChanged.connect(self._rebuild_service)
        self.asr_mode.currentIndexChanged.connect(lambda *_args: self._reset_vendor_probe())
        self._combo(grid, 7, "回复延迟", "voice.latency_profile", settings.SCHEMA["voice.latency_profile"]["choices"])
        self.mic_enabled = self._toggle(grid, 8, "读取麦克风", "mic.enabled")
        self.reply_voice = self._toggle(grid, 9, "语音回复", "voice.reply")
        self._rebuild_service()
        return page

    def _sync_custom_fields(self):
        visible = str(self.model_provider.currentData() or "") == "custom"
        for row, edit in zip((1, 2, 3), self.custom_edits):
            edit.setVisible(visible)
            label = self._custom_grid.itemAtPosition(row, 0).widget()
            if label is not None:
                label.setVisible(visible)

    def _route_table(self, vendor: str, mode: str) -> dict:
        route = (str(vendor or ""), str(mode or "stream"), False)
        table = self._asr_routes.get(route)
        if not isinstance(table, dict):
            table = {}
            self._asr_routes[route] = table
        return table

    def _bind_service_route(self):
        vendor = str(self.vendor.currentData() or "")
        mode = str(self.asr_mode.currentData() or "stream")
        if not vendor:
            self._probe_results = {}
            return "", mode, {}
        table = self._route_table(vendor, mode)
        self._probe_results = table
        return vendor, mode, table

    def _refresh_service_items(self):
        vendor, mode, table = self._bind_service_route()
        if not vendor:
            return
        if self._probe_inflight is not None:
            set_service_items_pending(self.service, True)
            return
        apply_service_probe_items(self.service, vendor, mode, False, table)

    def _refresh_vendor_items(self):
        if self._vendor_inflight is not None:
            set_vendor_items_pending(self.vendor)
            return
        mode = str(self.asr_mode.currentData() or "stream")
        tables = {vendor: self._asr_routes.get((vendor, mode, False), {})
                  for vendor in VENDOR_PROBE_ORDER}
        apply_vendor_probe_items(self.vendor, mode, False, tables,
                                 self._vendor_errors)

    def _render_probe_notices(self):
        text = "；".join(item for item in
                        (self._vendor_notice, self._service_notice) if item)
        if text:
            self.error.setText(text)
        elif self.error.text().startswith(("厂商探测", "识别服务探测")):
            self.error.clear()

    def _rebuild_service(self):
        self._reset_service_probe()
        current = str(self.service.currentData() or "auto")
        vendor = str(self.vendor.currentData() or "")
        mode = str(self.asr_mode.currentData() or "stream")
        chosen = fill_service_combo(
            self.service, self.host._asr_service_choices(vendor, mode),
            current, vendor, mode, False)
        if route_available(vendor, mode, chosen, False):
            self.session.set("voice.asr_service", chosen)
        else:
            message = asr_route_error("麦克风识别", vendor, mode, chosen, False)
            error_label = getattr(self, "error", None)
            if message and error_label is not None:
                error_label.setText(message)
        self._refresh_service_items()
        self._refresh_vendor_items()
        self.asr_mode.setVisible(bool(vendor))
        label = self._custom_grid.itemAtPosition(4, 0).widget()
        if label is not None:
            label.setVisible(bool(vendor))
        if getattr(self, "error", None) is not None:
            self._render_probe_notices()

    def _probe_service(self):
        if self._closed or self._probe_inflight is not None:
            return
        vendor, mode, _table = self._bind_service_route()
        if not vendor:
            return
        services = [item["key"] for item in asr_matrix.services(vendor, mode)]
        if not services:
            return
        self._probe_generation += 1
        generation = self._probe_generation
        self._probe_inflight = generation
        set_service_items_pending(self.service, True)
        payload = {"vendor": vendor, "mode": mode, "services": services,
                   "require_continuous": False}

        def work():
            return post_json(state.QUEUE + "/asr/probe", payload)

        def done(result, error):
            self._finish_service_probe(generation, vendor, mode, services,
                                       result, error)

        self.host._run_bg(work, done)

    def _finish_service_probe(self, generation, vendor, mode, services,
                              result, error):
        if self._closed or self._probe_inflight != generation:
            return
        self._probe_inflight = None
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
            table = self._route_table(vendor, mode)
            self._probe_results = table
            if notice:
                self._service_notice = (
                    notice + "；保留上次可用状态，不代表当前可用，重新展开可重试")
            else:
                table.update(rows)
                self._service_notice = ""
            apply_service_probe_items(self.service, vendor, mode, False, table)
            self._refresh_vendor_items()
            self._render_probe_notices()
        except RuntimeError:
            return

    def _reset_service_probe(self):
        self._probe_inflight = None
        self._probe_generation += 1
        self._service_notice = ""
        self._bind_service_route()

    def _probe_vendor(self):
        if self._closed or self._vendor_inflight is not None:
            return
        mode = str(self.asr_mode.currentData() or "stream")
        payloads = vendor_probe_payloads(VENDOR_PROBE_ORDER, mode, False)
        if not payloads:
            return
        self._vendor_generation += 1
        generation = self._vendor_generation
        self._vendor_inflight = generation
        set_vendor_items_pending(self.vendor)

        def work():
            return run_vendor_probes(post_json, payloads)

        def done(result, error):
            self._finish_vendor_probe(generation, mode, payloads, result, error)

        self.host._run_bg(work, done)

    def _finish_vendor_probe(self, generation, mode, payloads, result, error):
        if self._closed or self._vendor_inflight != generation:
            return
        self._vendor_inflight = None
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
                    self._vendor_errors[vendor] = notice
                else:
                    table = self._route_table(vendor, mode)
                    table.update(rows)
                    self._vendor_errors.pop(vendor, None)
            if failures:
                parts = "；".join(f"{asr_matrix.vendor_label(vendor)}：{detail}"
                                  for vendor, detail in failures.items())
                self._vendor_notice = (
                    "厂商探测失败：" + parts
                    + "；保留上次可用状态，不代表当前可用，重新展开可重试")
            else:
                self._vendor_notice = ""
            self._refresh_vendor_items()
            self._refresh_service_items()
            self._render_probe_notices()
        except RuntimeError:
            return

    def _reset_vendor_probe(self):
        self._vendor_inflight = None
        self._vendor_generation += 1
        self._vendor_errors = {}
        self._vendor_notice = ""
        self._refresh_vendor_items()
        self._render_probe_notices()

    def _experience_page(self):
        page, grid = self._page("回复与上下文体验", "先用推荐档位，之后可以在完整设置里细调。")
        self.context = self._combo(grid, 0, "上下文拼接", "voice.context_profile", settings.SCHEMA["voice.context_profile"]["choices"])
        self._stepper(grid, 1, "语音音量", "voice.gain")
        self._stepper(grid, 2, "麦克风每分钟回复", "mic.reply_per_minute")
        self._stepper(grid, 3, "弹幕每分钟回复", "danmaku.reply_per_minute")
        self._stepper(grid, 4, "主动发言间隔", "chat.min_gap")
        self.rvc_enabled = self._toggle(grid, 5, "启用 RVC 翻唱", "voice.rvc_enabled")
        self.float_player = self._toggle(grid, 6, "播放器悬浮窗", "ui.float_player")
        self.context_note = QLabel("")
        self.context_note.setObjectName("desc")
        self.context_note.setWordWrap(True)
        grid.addWidget(self.context_note, 7, 0, 1, 2)
        self.context.currentIndexChanged.connect(self._refresh_experience_note)
        self._refresh_experience_note()
        return page

    def _context_changed(self):
        self._refresh_experience_note()

    def _refresh_experience_note(self):
        """回复体验页显示统一回复性能的最终值，不只写档位说明。"""
        from lib import reply_performance

        values = self.session.original | self.session.pending
        state = reply_performance.effective(values)
        if bool(state.get("automatic")):
            index = self.context.findData(str(state.get("context_profile") or ""))
            if index >= 0:
                self.context.blockSignals(True)
                self.context.setCurrentIndex(index)
                self.context.blockSignals(False)
        self.context.setEnabled(not bool(state.get("automatic")))
        notes = {"minimal": "精简：更快、更省 token，不带小结和其它平台上下文。",
                 "balanced": "标准：保留对话、现场、小结和其它平台上下文。",
                 "full": "完整：更多历史和现场细节，适合复杂连续对话。",
                 "custom": "自定义：在完整设置里逐项调整。"}
        hint = notes.get(str(state.get("context_profile") or "balanced"), "")
        _state, text, _allowed = proactive_values(values)
        self.context_note.setText((hint + "\n" if hint else "") + "当前实际：" + text)

    def _done_page(self):
        page, grid = self._page("检查并完成", "确认摘要后一次保存；依赖状态只用于提醒，不阻断可选功能。")
        self.summary = QLabel("正在检查本机依赖…")
        self.summary.setObjectName("desc")
        self.summary.setWordWrap(True)
        grid.addWidget(self.summary, 0, 0, 1, 2)
        return page

    def _load_source(self):
        def done(result, error):
            if error is not None or not result or self._source_touched:
                return
            self.mode.setCurrentIndex(max(self.mode.findData(str(result.get("mode") or "douyin")), 0))
            self.douyin_room.setText(str(result.get("douyin_room") or ""))
            self.bili_room.setText(str(result.get("bilibili_room") or ""))
            self._sync_rooms()
            self._source_touched = False

        self.host._run_bg(lambda: get_json(state.QUEUE + "/live/source"), done)

    def _run_check(self):
        def call():
            from lib import setup_check

            return setup_check.check_all()

        def done(result, error):
            if error is not None:
                self.summary.setText(f"自检失败：{error}；仍可保存当前配置。")
                return
            self._check_result = result
            rows = []
            for item in result.get("items") or []:
                status = "已就位" if item.get("ok") else ("可选项" if item.get("blocked") else "未找到")
                rows.append(f"{item.get('title')}：{status}")
            self.summary.setText("\n".join(rows) or "依赖检查完成")

        self.host._run_bg(call, done)

    def _go(self, index):
        index = max(0, min(index, len(STEPS) - 1))
        self.stack.setCurrentIndex(index)
        self._sync_step_labels()
        self.back.setEnabled(index > 0)
        self.next.setText("完成并应用" if index == len(STEPS) - 1 else "下一步")

    def _sync_step_labels(self) -> None:
        palette = theme.palette(state.RESOLVED, state.ACCENT)
        current = self.stack.currentIndex()
        for position, label in enumerate(self.step_labels):
            color = palette["accent_text"] if position == current else palette["muted"]
            label.setStyleSheet(f"color:{color};")

    def restyle(self) -> None:
        super().restyle()
        if getattr(self, "step_labels", None):
            self._sync_step_labels()

    def _next_step(self):
        index = self.stack.currentIndex()
        if index == 0:
            mode = str(self.mode.currentData() or "douyin")
            if mode in ("douyin", "both") and not self.douyin_room.text().strip():
                self.error.setText("请先填写抖音房间号")
                return
            if mode in ("bilibili", "both") and not self.bili_room.text().strip():
                self.error.setText("请先填写 B站房间号")
                return
        if index == 1:
            route_error = self._asr_route_error()
            if route_error:
                self.error.setText(route_error)
                return
        if index == 1 and str(self.model_provider.currentData() or "") == "custom":
            values = [str(self.session.get(key) or "").strip() for key in ("llm.base_url", "llm.api_key", "llm.model")]
            if not all(values):
                self.error.setText("自定义连接需要同时填写地址、API Key 和模型名")
                return
        self.error.clear()
        if index == len(STEPS) - 1:
            self._finish()
        else:
            self._go(index + 1)

    def _asr_route_error(self):
        return probe_route_error(
            "麦克风识别",
            str(self.vendor.currentData() or ""),
            str(self.asr_mode.currentData() or "stream"),
            str(self.session.get("voice.asr_service") or "auto"), False,
            self._probe_results)

    def _apply_real_controls(self, changed):
        for key, method in (("mic.enabled", "set_mic_enabled"),
                            ("voice.reply", "set_reply_voice"),
                            ("chat.recall", "set_chat_recall")):
            if key not in changed:
                continue
            fn = getattr(self.host, method, None)
            if not callable(fn):
                continue
            try:
                fn(bool(settings.get(key)))
            except Exception as error:  # noqa: BLE001 - 应用失败要让用户看见
                self.error.setText(f"{settings.SCHEMA[key]['label']}没有生效：{str(error)[:60]}")
                return False
        if "ui.float_player" in changed:
            on = bool(settings.get("ui.float_player"))
            fn = getattr(self.host, "_set_player_float", None)
            try:
                if callable(fn):
                    fn(on)
                alive = getattr(self.host, "_player_float_alive", None)
                actual = bool(alive()) if callable(alive) else on
            except Exception as error:  # noqa: BLE001 - 应用失败要让用户看见
                self.error.setText(f"播放器悬浮窗没有生效：{str(error)[:60]}")
                return False
            if actual != on:
                self.error.setText("播放器悬浮窗没有生效")
                return False
        if changed:
            try:
                sync_panel = getattr(self.host, "_sync_panel_controls", None)
                if callable(sync_panel):
                    sync_panel()
                sync_frequency = getattr(self.host, "_sync_frequency_lock", None)
                if callable(sync_frequency):
                    sync_frequency()
            except Exception as error:  # noqa: BLE001 - 已保存，但要让用户看见同步失败
                self.error.setText(f"主面板没有同步：{str(error)[:60]}")
                return False
        return True

    @staticmethod
    def _post_result(url, payload, label):
        result = post_json(url, payload)
        if isinstance(result, dict) and result.get("ok") is False:
            raise RuntimeError(f"{label}失败：{result.get('error') or '中台没接受'}")

    def _finish(self):
        if self._closed or self._applying:
            return
        route_error = self._asr_route_error()
        if route_error:
            self.error.setText(route_error)
            return
        try:
            changed = self.session.save()
        except (ValueError, KeyError) as error:
            self.error.setText(str(error))
            return
        if not self._apply_real_controls(changed):
            return
        payload = {"mode": str(self.mode.currentData() or "douyin"),
                   "douyin_room": self.douyin_room.text().strip(),
                   "bilibili_room": self.bili_room.text().strip()}
        self._mic_reload_pending = bool(changed) or self._mic_reload_pending
        source_touched = bool(self._source_touched)
        self.error.clear()
        self._applying = True

        def work():
            if source_touched:
                self._post_result(state.QUEUE + "/live/source", payload, "直播源")
            self._post_result(state.QUEUE + "/app/config", {"set": {}}, "应用设置")
            if self._mic_reload_pending:
                self._post_result(state.QUEUE + "/mic/reload", {}, "重载麦克风")
            return True

        def done(_result, error):
            if self._closed:
                return
            self._applying = False
            if error is not None:
                try:
                    self.error.setText(f"应用失败：{str(error)[:80]}；可再次点击完成重试")
                except RuntimeError:
                    return
                return
            self._source_touched = False
            self._mic_reload_pending = False
            self._allow_close = True
            try:
                self.accept()
            except RuntimeError:
                return

        self.host._run_bg(work, done)

    def _open_settings(self):
        if callable(self._on_open_settings):
            self._allow_close = True
            self.reject()
            QTimer.singleShot(0, self._on_open_settings)

    def done(self, result):
        self._closed = True
        super().done(result)

    def reject(self):
        dirty = self.session.changed_keys() or self._source_touched
        if not self._allow_close and dirty and not confirm_dialog(
                self, "退出向导", "配置还没有应用，确定退出吗？", accept_text="退出向导"):
            return
        self._allow_close = True
        super().reject()
