"""Console 的界面组装：右栏（服务清单 + 桌宠设置 + 直播设置）。

P7 拆分产物（第 5 步）：原来这 280 多行都堆在 `Console.__init__` 里。
搬成方法后 `__init__` 只留调用顺序，界面结构和控件名一个没变。
"""
from __future__ import annotations

import os
import threading
import time

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSlider,
    QStyle,
    QTextEdit,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

import console_state as state
from console_helpers import (
    SERVICES,
    get_json,
    load_chat_frequency,
    load_chat_recall,
    load_desktop_enabled,
    load_mic_enabled,
    load_mic_reply_all,
    load_reply_voice,
    missing_path,
)
from console_settings import Stepper
from console_state import (
    load_commentary,
    load_pin_flag,
    load_screen_vision,
    service_running,
)
from console_widgets import (
    ClickLabel,
    NoWheelCombo,
    ScrollingLabel,
    ServiceRow,
    Spinner,
    StatusBar,
    ToggleSwitch,
    _section_font,
    install_rounded_popup,
)
from logger import get_logger
from 对话面板 import ChatLogView

log = get_logger("console")


def _panel_combo(tip: str) -> NoWheelCombo:
    """主窗口设置下拉：复用 NoWheelCombo 的令牌箭头，保留固定宽度和说明 tooltip。"""
    combo = NoWheelCombo()
    combo.setFixedWidth(150)
    try:
        # NoWheelCombo 默认把 tooltip 设成当前选项全文；这三项要保留说明文字。
        combo.currentTextChanged.disconnect(combo.setToolTip)
    except (RuntimeError, TypeError):
        pass
    combo.setToolTip(tip)
    return combo


class LayoutMixin:
    """界面组装（P7 拆出来的方法组）。"""

    def _build_right_panel(self, grid) -> None:
        """右栏：服务清单卡 + 桌宠设置卡 + 直播设置卡，整列挂到 grid 第 0 行第 1 列。"""
        # 右：服务
        service_title = QLabel("服务")
        service_title.setObjectName("section")
        service_title.setFont(_section_font())
        service_title.setFixedHeight(22)
        right_col = QWidget()
        right_col.setObjectName("column")
        self.right_col = right_col
        right_col.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        right_l = QVBoxLayout(right_col)
        right_l.setContentsMargins(0, 0, 0, 0)
        right_l.setSpacing(6)
        right_l.addWidget(service_title)
        service_card = QFrame()
        service_card.setObjectName("card")
        service_card.setFixedWidth(401)
        service_card.setMinimumHeight(180)
        sl = QVBoxLayout(service_card)
        sl.setContentsMargins(12, 8, 12, 8)
        sl.setSpacing(2)
        svc_grid = QGridLayout()
        svc_grid.setHorizontalSpacing(14)
        svc_grid.setVerticalSpacing(4)
        self.rows = []
        for index, item in enumerate(SERVICES):
            row = ServiceRow(item, self.restart_service)
            if item.get("id") == "chorus":
                self._chorus_row = row
            self.rows.append(row)
            svc_grid.addWidget(row, index // 2, index % 2)
        svc_grid.setColumnStretch(0, 1)
        svc_grid.setColumnStretch(1, 1)
        # 行也等分：服务和设置卡不一样高，行不拉伸的话下面会空一大块
        rows_count = (len(SERVICES) + 1) // 2
        for row_index in range(rows_count):
            svc_grid.setRowStretch(row_index, 1)
        sl.addLayout(svc_grid, 1)
        right_l.addWidget(service_card, 3)

        def _settings_row(label_text, widget, tip="", cell_width=96):
            """一行设置：左边名字，右边控件，控件右边缘统一对齐。

            返回固定高 34 的 QWidget（不是 layout）：固定高度再居中放进网格，
            上下留白才等宽；直接塞 layout 会跟着行高拉伸，最后一行贴边。
            cell_width 可放宽：下拉框这类控件比开关宽，96 会把字裁掉。
            """
            row = QWidget()
            row.setFixedHeight(30)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(QLabel(label_text))
            line.addStretch(1)
            cell = QWidget()
            cell.setFixedWidth(cell_width)
            cell_layout = QHBoxLayout(cell)
            cell_layout.setContentsMargins(0, 0, 0, 0)
            cell_layout.addStretch(1)
            cell_layout.addWidget(widget)
            line.addWidget(cell)
            if tip:
                widget.setToolTip(tip)
            return row

        def _settings_card(title, builders, height, extras=None):
            label = QLabel(title)
            label.setObjectName("section")
            label.setFont(_section_font())
            label.setFixedHeight(22)
            right_l.addWidget(label)
            card = QFrame()
            card.setObjectName("card")
            card.setFixedWidth(401)
            card.setMinimumHeight(0)  # 高度由内容撑开，再靠上下的同权 stretch 居中
            card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
            box = QVBoxLayout(card)
            box.setContentsMargins(10, 8, 10, 8)
            box.setSpacing(8)
            # 上下各一个等权 stretch：内容居中，上下留白自然等宽
            box.addStretch(1)
            rows = [builder() for builder in builders]
            for start in range(0, len(rows), 2):
                line = QHBoxLayout()
                line.setSpacing(10)
                line.addWidget(rows[start], 1)
                if start + 1 < len(rows):
                    line.addWidget(rows[start + 1], 1)
                else:
                    # 落单的一行也要占满左半格：用同宽的占位控件，别用 stretch，
                    # 否则它的开关会往里缩 5 像素，和上面那列对不齐
                    spacer = QWidget()
                    spacer.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
                    line.addWidget(spacer, 1)
                box.addLayout(line)
            # 整行控件（下拉框这类比开关宽，两列塞不下会裁字）
            for extra in extras or []:
                box.addWidget(extra)
            box.addStretch(1)
            right_l.addWidget(card, 2)
            return card

        # ---- 桌宠设置：管它自己怎么听、怎么说 ----
        # 2026-11-12 逻辑合并（用户定）：语音回复 / 读麦克风 / 电脑声音 / 全部回复
        # 收进一个「游戏模式」总开关，面板上不再各占一行。
        # 控件对象仍然建出来——console_mixins 的 setter 和 控制台.py 的同步会引用它们。
        self.reply_voice = ToggleSwitch(load_reply_voice(), on_change=self.set_reply_voice)
        self.mic_enabled = ToggleSwitch(load_mic_enabled(), on_change=self.set_mic_enabled)
        self.desktop_listen = ToggleSwitch(load_desktop_enabled(), on_change=self.set_desktop_enabled)
        self.screen_vision = ToggleSwitch(load_screen_vision(), on_change=self.set_screen_vision)
        # 游戏解说：不再是独立开关，改由「选游戏」决定（选了游戏＝开，选「不按游戏」＝关）
        self.commentary_on = ToggleSwitch(load_commentary(), on_change=self.set_commentary)
        self.mic_reply_all = ToggleSwitch(load_mic_reply_all(),
                                          on_change=self._on_mic_reply_all)
        # 主动发言：2026-11-12 从面板移除开关（用户定）；键与已存值保留，设置页可配。
        # 控件对象仍然建出来——设置保存后 _sync_panel_controls 要同步它的显示。
        self.chat_recall = ToggleSwitch(load_chat_recall(), on_change=self.set_chat_recall)
        # 游戏模式：按具体游戏切 ROI 和解说侧重，一款一份配置（同是 FPS 也要分开）
        self.game_mode = _panel_combo("按具体游戏切换识别区域和解说侧重；带 * 的还没校准")
        self.game_mode.addItem("不按游戏", "none")
        try:
            info = get_json(state.QUEUE + "/game/profile") or {}
            for prof in info.get("profiles") or []:
                label = str(prof.get("name") or prof.get("id"))
                if prof.get("needs_calibration"):
                    label += "*"
                self.game_mode.addItem(label, str(prof.get("id")))
            idx = self.game_mode.findData(str(info.get("selected") or "none"))
            if idx >= 0:
                self.game_mode.setCurrentIndex(idx)
        except Exception:  # noqa: BLE001 - 读不到游戏模式列表就用默认项
            log.info("游戏模式列表读取失败")
        self.game_mode.currentIndexChanged.connect(self._on_game_mode)
        # 弹层统一走 install_rounded_popup：透明容器 + 手画白底圆角，去掉系统描边和阴影。
        # 这里不再手动设调色板/自动填充——那会在圆角外铺出白色方块。
        install_rounded_popup(self.game_mode)
        # 识别哪块屏幕：2026-11-12 从设置页搬上来的（用户要求面板就能选）
        self.screen_pick = _panel_combo("盯哪块屏幕识别；选完立刻生效")
        # 默认「不看屏幕」；选项按实际屏幕数量生成——单屏用户不该看到「两块一起看」
        self.screen_pick.addItem("不看屏幕", "none")
        try:
            info = get_json(state.QUEUE + "/screen/screens", timeout=1.0) or {}
            screens = info.get("screens") or []
            for item in screens:
                self.screen_pick.addItem(
                    f"屏幕 {item['index']}（{item['width']}x{item['height']}）",
                    str(item["index"]))
            if len(screens) >= 2:
                self.screen_pick.addItem("两块一起看", "all")
            from lib import settings as _store_local

            current = str(info.get("target") or "all")
            if not bool(_store_local.get("screen.enabled")):
                current = "none"
            elif current == "all" and len(screens) < 2:
                # 单屏时没有「两块一起看」，退回第一块屏
                current = str(screens[0]["index"]) if screens else "none"
            idx = self.screen_pick.findData(current)
            if idx >= 0:
                self.screen_pick.setCurrentIndex(idx)
        except Exception as error:  # noqa: BLE001 - 拿不到屏幕列表就只留「两块一起看」
            log.warning("[面板] 屏幕列表读取失败：%s", error)
        install_rounded_popup(self.screen_pick)
        self.screen_pick.currentIndexChanged.connect(self._on_screen_pick)

        # 说话频率：一个下拉同时控解说和主动发言的间隔倍数；实际值统一由回复性能计算。
        self.chat_frequency = _panel_combo(
            "主动发言间隔和上下文由统一回复性能计算；0 表示暂停全部")
        for label, value in (("安静", "quiet"), ("正常", "normal"), ("爱说", "chatty")):
            self.chat_frequency.addItem(label, value)
        current = load_chat_frequency()
        index = max(0, self.chat_frequency.findData(current))
        self.chat_frequency.setCurrentIndex(index)
        self.chat_frequency.currentIndexChanged.connect(self.set_chat_frequency)
        install_rounded_popup(self.chat_frequency)
        from lib import settings as _store

        def _toggle(key: str, default: bool = True):
            """面板上的常用开关：点一下立刻写设置（和设置页同一个存储）。"""
            return ToggleSwitch(bool(_store.get(key) if _store.get(key) is not None else default),
                               on_change=lambda on, k=key: _store.set(k, bool(on)))

        # 说话调频：开＝按弹幕多少自动切爱说/正常/安静。
        # 2026-11-12 用户要求放面板、和别的开关对齐；标签不写「按活跃度」太抽象。
        # 开关一动立刻按统一回复性能刷新实际档位，不等 5 秒轮询。
        def _auto_frequency(on):
            _store.set("chat.auto_frequency", bool(on))
            self._sync_frequency_lock(force=True)

        self.auto_frequency = ToggleSwitch(bool(_store.get("chat.auto_frequency")),
                                           on_change=_auto_frequency)
        self.voice_direct = _toggle("voice.direct")
        self.voice_tools = _toggle("voice.direct_tools")
        self.voice_web = _toggle("voice.direct_web")
        self.bubble_each = _toggle("billing.bubble")

        # 2026-11-12 用户澄清：不要把四个开关并成一个总开关，
        # 只有「游戏解说」归到游戏模式里，其余各回各位。
        # 解说由「选游戏」驱动：启动时按当前选择校正一次（只在真的不一致时写盘）
        try:
            _want_commentary = str(self.game_mode.currentData() or "none") != "none"
            if bool(_store.get("commentary.enabled")) != _want_commentary:
                _store.set("commentary.enabled", _want_commentary)
                self.commentary_on.setChecked(_want_commentary)
        except (OSError, KeyError) as error:
            log.warning("解说开关随游戏选择校正失败：%s", error)
        self.pet_card = _settings_card("桌宠设置", [
            lambda: _settings_row("语音回复", self.reply_voice, "开：桌宠会念出回复"),
            lambda: _settings_row("读麦克风", self.mic_enabled, "开：听你说话并接话"),
            lambda: _settings_row("电脑声音", self.desktop_listen,
                                  "开：听电脑上正在放的所有声音（游戏、音乐、视频）"),
            lambda: _settings_row("全部回复", self.mic_reply_all,
                                  "开：每句话都回；关：只回叫到它的"),
            lambda: _settings_row("每轮弹气泡", self.bubble_each,
                                  "开：每轮回复都弹气泡；关：回复不弹，解说照弹"),
            # 说话调频排进网格，和其它开关同一列对齐（用户要求）
            lambda: _settings_row("说话调频", self.auto_frequency,
                                  "开：按弹幕多少自动换档，下面的频率不生效；关：用手动档位"),
        ], 92, extras=[
            # 下拉框比开关宽，单独占一整行，否则两列里会把文字裁掉
            _settings_row("选游戏", self.game_mode,
                          "选了游戏才开解说（选「不按游戏」＝解说关）；带 * 的还没校准", cell_width=150),
            _settings_row("说话频率", self.chat_frequency,
                          "安静＝说得少，爱说＝说得多；解说和主动发言一起变", cell_width=150),
            # 2026-11-12 用户要求：「屏幕识别」开关不显示，
            # 由「识别屏幕」决定——选了屏就开，选「不看屏幕」就关（同游戏解说那套）
            _settings_row("识别屏幕", self.screen_pick,
                          "选一块屏＝开屏幕识别；选「不看屏幕」＝关", cell_width=150),
        ])
        # 2026-11-12 修死锁：以前解说关着就把「选游戏」禁用了，
        # 可「选了游戏才会开解说」——于是永远选不了游戏。
        # 现在选游戏永远可点，解说状态由它反推。
        self._commentary_widgets = ()

        # ---- 直播设置：两个平台共用唱歌规则与最小礼物单位 ----
        self._live_platform, self._live_mode = self._initial_live_platform()
        self._live_mode = str(self._live_mode or "douyin")

        def live_value(key):
            # 只有一个来源：data/settings.json（2026-11-12 合并掉三个老配置文件）
            return state.settings.get(state.LIVE_SETTING_KEYS.get(key, key))

        self.welcome_on = ToggleSwitch(bool(live_value("welcome")),
                                       on_change=lambda on: self._save_live_value("welcome", on))
        self.gift_on = ToggleSwitch(bool(live_value("gift")),
                                    on_change=lambda on: self._save_live_value("gift", on))
        self.follow_on = ToggleSwitch(bool(live_value("follow")),
                                      on_change=lambda on: self._save_live_value("follow", on))
        self.require_gift = ToggleSwitch(bool(live_value("require_gift")),
                                         on_change=self._on_require_gift)
        self.moderator_free = ToggleSwitch(bool(live_value("moderator_free")),
                                           on_change=lambda on: self._save_live_value("moderator_free", on))
        self.gift_voice = ToggleSwitch(bool(state.settings.get("gift.thanks_voice")),
                                       on_change=self._on_gift_voice)

        cost_cell = QWidget()
        cost_cell.setMinimumWidth(250)
        cell_layout = QHBoxLayout(cost_cell)
        cell_layout.setContentsMargins(0, 0, 0, 0)
        cell_layout.setSpacing(4)
        self.live_cost_stepper = Stepper(
            "song.cost", self._on_live_cost_changed, on_invalid=self._live_cost_invalid)
        self.cost_label = self.live_cost_stepper.value_edit
        cell_layout.addWidget(self.live_cost_stepper, 1)
        self._cost_widgets = tuple(
            widget for widget in (self.live_cost_stepper.minus, self.live_cost_stepper.value_edit,
                                  self.live_cost_stepper.unit_label, self.live_cost_stepper.plus)
            if widget is not None)

        self.live_cost_name = QLabel("唱歌费用")
        self.live_cost_name.setStyleSheet("font-size:9pt;")
        self.live_mod_name = QLabel("房管唱歌免费")

        def _cost_row():
            row = QWidget()
            row.setFixedHeight(32)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(self.live_cost_name, 0, Qt.AlignVCenter)
            line.addStretch(1)
            line.addWidget(cost_cell)
            return row

        def _live_row(label_widget, widget, tip=""):
            row = QWidget()
            row.setFixedHeight(30)
            line = QHBoxLayout(row)
            line.setContentsMargins(0, 0, 0, 0)
            line.addWidget(label_widget)
            line.addStretch(1)
            cell = QWidget()
            cell.setFixedWidth(76)
            cell_layout2 = QHBoxLayout(cell)
            cell_layout2.setContentsMargins(0, 0, 0, 0)
            cell_layout2.addStretch(1)
            cell_layout2.addWidget(widget)
            line.addWidget(cell)
            if tip:
                widget.setToolTip(tip)
            return row

        # 标题行 + 右上角的平台切换按钮（双平台时才出现）
        header = QWidget()
        # 标题这一行必须透底：QWidget 默认带一层灰，会露出白条（审美规范：标题栏透明）
        header.setObjectName("sectionHeader")
        header.setStyleSheet("QWidget#sectionHeader { background: transparent; }")
        header.setAttribute(Qt.WA_StyledBackground, False)
        header.setAutoFillBackground(False)
        header.setFixedHeight(22)
        header_line = QHBoxLayout(header)
        header_line.setContentsMargins(0, 0, 0, 0)
        header_line.setSpacing(6)
        self.live_title_label = live_title = QLabel("直播设置")
        live_title.setObjectName("section")
        live_title.setFont(_section_font())
        live_title.setFixedHeight(22)
        self.live_platform_btn = QPushButton("")
        self.live_platform_btn.setObjectName("livePlatformChip")
        self.live_platform_btn.setFixedHeight(22)
        self.live_platform_btn.setCursor(Qt.PointingHandCursor)
        self.live_platform_btn.clicked.connect(self._toggle_live_platform)
        header_line.addWidget(live_title)
        header_line.addStretch(1)
        header_line.addWidget(self.live_platform_btn)
        right_l.addWidget(header)

        live_card = QFrame()
        live_card.setObjectName("card")
        live_card.setFixedWidth(401)
        live_card.setMinimumHeight(0)
        live_card.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        live_box = QVBoxLayout(live_card)
        live_box.setContentsMargins(10, 8, 10, 8)
        live_box.setSpacing(8)
        live_box.addStretch(1)
        live_rows = [
            _live_row(QLabel("进场欢迎"), self.welcome_on, "开：有人进来就说；关：不说"),
            _live_row(QLabel("礼物感谢"), self.gift_on, "开：收到礼物念一句；关：只弹气泡"),
            _live_row(QLabel("关注感谢"), self.follow_on, "开：有人关注就谢；关：不说"),
            _live_row(QLabel("唱歌礼物"), self.require_gift, "开：唱歌要先送；关：谁都能点"),
            _live_row(self.live_mod_name, self.moderator_free, "开：房管唱歌不扣费；关：照扣"),
            # 从设置页挪上来的常用开关，放这一排正好凑满两列
            _live_row(QLabel("语音直连"), self.voice_direct, "开：语音直接交给模型回；关：走完整链路"),
            # 「允许工具」「允许联网」2026-11-12 挪进设置页的「模型设置」卡：
            # 它们管的是语音直连能给模型什么权限，跟着提供商一起配更顺。
            # 「每轮弹气泡」2026-11-12 挪进「桌宠设置」卡：它管的是桌宠怎么说话，不是直播行为
        ]
        live_grid = QGridLayout()
        live_grid.setContentsMargins(0, 0, 0, 0)
        live_grid.setHorizontalSpacing(10)
        live_grid.setVerticalSpacing(8)
        live_grid.setColumnStretch(0, 1)
        live_grid.setColumnStretch(1, 1)
        for index, row in enumerate(live_rows):
            row.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
            live_grid.addWidget(row, index // 2, index % 2)
        live_box.addLayout(live_grid)
        live_box.addWidget(_cost_row())
        live_box.addStretch(1)
        right_l.addWidget(live_card, 2)
        self.live_card = live_card
        self._apply_live_platform()
        self._live_mode_timer = QTimer(self)
        self._live_mode_timer.timeout.connect(self._refresh_live_mode)
        self._live_mode_timer.start(5000)
        self._freq_timer = QTimer(self)
        self._freq_timer.timeout.connect(self._sync_frequency_lock)
        self._freq_timer.start(5000)
        grid.addWidget(right_col, 0, 1)

    def _build_left_card(self, grid) -> None:
        """左栏：正在播放卡（封面、歌名、歌词、进度、音量、播放方式、背景歌单）。"""
        # 左：播放器（标题右边带「悬浮」）
        left_header = QHBoxLayout()
        left_header.setSpacing(6)
        left_title = QLabel("正在播放")
        left_title.setObjectName("section")
        left_title.setFont(_section_font())
        left_title.setFixedHeight(22)
        left_header.addWidget(left_title)
        left_header.addStretch(1)
        self.player_float_btn = QPushButton("悬浮")
        self.player_float_btn.setFixedSize(46, 22)
        self.player_float_btn.setObjectName("headerLink")
        self.player_float_btn.setToolTip("把播放器和排队拎成独立窗口")
        self.player_float_btn.clicked.connect(self.toggle_player_float)
        left_header.addWidget(self.player_float_btn)
        left_col = QWidget()
        left_col.setObjectName("column")
        self.left_col = left_col
        left_col.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        left_l = QVBoxLayout(left_col)
        left_l.setContentsMargins(0, 0, 0, 0)
        left_l.setSpacing(8)
        left_l.addLayout(left_header)
        player = QFrame()
        player.setObjectName("card")
        player.setFixedWidth(401)
        player.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)
        self.player_card = player
        self.player_card = player
        pl = QVBoxLayout(player)
        pl.setContentsMargins(12, 12, 12, 12)
        self._player_layout = pl
        pl.setSpacing(10)
        self.cover = QLabel()
        
        self.cover.setAlignment(Qt.AlignCenter)
        self.cover.setText("♪")
        _cover_tokens = state.tokens()
        self.cover.setStyleSheet(
            f"background:{_cover_tokens['disabled_bg']}; border:1px dashed "
            f"{_cover_tokens['border']}; border-radius:10px; "
            f"color:{_cover_tokens['faint']}; font-size:26pt;")
        pl.addWidget(self.cover, 0, Qt.AlignHCenter)
        self.cover.setCursor(Qt.PointingHandCursor)
        # 不用 tooltip：它和主窗口的样式不共用，在这套半透明窗口上会渲染成一块纯黑，
        # 改成悬停时把提示写到底部状态栏（见 eventFilter 的 Enter/Leave）。
        self.cover.installEventFilter(self)
        self._cover_press = None
        pl.addSpacing(6)
        self.progress = QProgressBar(self.player_card)
        self.progress.setRange(0, 1000)
        self.progress.setTextVisible(False)
        self.progress.setFixedHeight(4)
        self.progress.setStyleSheet(self._progress_style())
        self.progress.setVisible(False)
        # 进度条藏起来时那一行也要占着位置：否则「有歌/没歌」切换时下面所有东西上下跳 14 像素，
        # 看起来就是播放器在缩放。
        self.progress_holder = QWidget()
        self.progress_holder.setFixedHeight(4)
        holder = QHBoxLayout(self.progress_holder)
        holder.setContentsMargins(0, 0, 0, 0)
        holder.setSpacing(0)
        holder.addWidget(self.progress)
        pl.addWidget(self.progress_holder, 0, Qt.AlignHCenter)
        self.song = ScrollingLabel("没有在放歌")
        self.song.setObjectName("song")
        self.song.setAlignment(Qt.AlignCenter)
        self.song.setFixedHeight(28)
        pl.addWidget(self.song)
        self.meta = QLabel("")
        self.meta.setObjectName("muted")
        self.meta.setAlignment(Qt.AlignCenter)
        self.meta.setFixedHeight(18)
        pl.addWidget(self.meta)
        # 歌词用可滚动的富文本：长句折成三四行时不再被固定高度拦腰切断，
        # 每次更新只保留上一句、当前句、下一句，超过就自动滚到当前句。
        self.lyric = QTextEdit()
        self.lyric.setObjectName("lyric")
        self.lyric.setReadOnly(True)
        self.lyric.setFrameShape(QFrame.NoFrame)
        self.lyric.setFixedHeight(74)
        self.lyric.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lyric.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.lyric.setStyleSheet(
            "QTextEdit { background:transparent; border:none; padding:0; }")
        self.lyric.setAlignment(Qt.AlignCenter)
        pl.addWidget(self.lyric)
        self.controls_box = QWidget()
        controls_layout = QVBoxLayout(self.controls_box)
        controls_layout.setContentsMargins(0, 0, 0, 0)
        controls_layout.setSpacing(2)
        transport = QHBoxLayout()
        transport.addStretch(1)
        self.transport_buttons = {}
        for key, icon, slot, tip in (("prev", QStyle.SP_MediaSkipBackward, self.prev_song, "上一首"),
                                     ("play", QStyle.SP_MediaPlay, self.toggle_pause, "播放或暂停"),
                                     ("next", QStyle.SP_MediaSkipForward, self.next_song, "下一首")):
            button = QToolButton()
            button.setObjectName("transport")
            button.setIcon(self._transport_icon(icon))
            button.setIconSize(QSize(18, 18))
            button.setFixedSize(40, 34)
            button.setToolTip(tip)
            button.clicked.connect(slot)
            self.transport_buttons[key] = button
            transport.addWidget(button)
        transport.addStretch(1)
        controls_layout.addLayout(transport)
        pl.addWidget(self.controls_box)
        volume = QHBoxLayout()
        volume.setSpacing(10)
        volume.addStretch(1)
        form = QGridLayout()
        form.setContentsMargins(0, 0, 0, 0)
        form.setHorizontalSpacing(8)
        form.setVerticalSpacing(8)
        form.setColumnMinimumWidth(0, 64)
        form.setColumnStretch(1, 1)

        def form_label(text):
            label = QLabel(text)
            label.setObjectName("muted")
            label.setFixedWidth(64)
            label.setFixedHeight(26)
            label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            return label

        self.volume_slider = QSlider(Qt.Horizontal)
        self.volume_slider.setFixedWidth(184)  # 和「随机/顺序/循环」三按钮等长
        self.volume_slider.setFixedHeight(26)
        self.volume_slider.setRange(0, 100)
        try:
            self.volume_slider.setValue(int(float(get_json(state.QUEUE + "/volume").get("volume", 0.7)) * 100))
        except Exception:  # noqa: BLE001 - 音量读不到就用滑杆默认值
            self.volume_slider.setValue(70)
        self.volume_slider.valueChanged.connect(self.set_volume)
        form.addWidget(form_label("歌曲音量"), 0, 0)
        form.addWidget(self.volume_slider, 0, 1, Qt.AlignRight)

        self.voice_slider = QSlider(Qt.Horizontal)
        self.voice_slider.setFixedWidth(184)
        self.voice_slider.setFixedHeight(26)
        self.voice_slider.setRange(0, 100)
        try:
            self.voice_slider.setValue(int(float(get_json(state.QUEUE + "/volume/voice").get("volume", 0.7)) * 100))
        except Exception:  # noqa: BLE001 - 语音音量读不到就用默认值
            self.voice_slider.setValue(70)
        self.voice_slider.valueChanged.connect(self.set_voice_volume)
        form.addWidget(form_label("语音音量"), 1, 0)
        form.addWidget(self.voice_slider, 1, 1, Qt.AlignRight)

        mode_box = QWidget()
        mode_row = QHBoxLayout(mode_box)
        mode_row.setContentsMargins(0, 0, 0, 0)
        mode_row.setSpacing(8)
        mode_row.addStretch(1)
        self.mode_buttons = {}
        for key, label in (("random", "随机"), ("order", "顺序"), ("loop", "循环")):
            button = QPushButton(label)
            button.setObjectName("pill")
            button.setCheckable(True)
            button.setFixedSize(56, 26)
            button.clicked.connect(lambda _=False, k=key: self.set_play_mode(k))
            self.mode_buttons[key] = button
            mode_row.addWidget(button)
        form.addWidget(form_label("播放方式"), 2, 0)
        form.addWidget(mode_box, 2, 1)

        ambient_box = QWidget()
        ambient_row = QHBoxLayout(ambient_box)
        ambient_row.setContentsMargins(0, 0, 0, 0)
        ambient_row.setSpacing(8)
        ambient_row.addStretch(1)
        self.ambient_pick = QPushButton("选择")
        self.ambient_pick.setObjectName("pill")
        self.ambient_pick.setFixedSize(56, 26)
        self.ambient_pick.clicked.connect(self.pick_ambient)
        ambient_row.addWidget(self.ambient_pick)
        self.ambient_songs = QPushButton("列表")
        self.ambient_songs.setObjectName("pill")
        self.ambient_songs.setFixedSize(56, 26)
        self.ambient_songs.clicked.connect(self.show_songs)
        ambient_row.addWidget(self.ambient_songs)
        self.ambient_toggle = QPushButton("关")
        self.ambient_toggle.setObjectName("ambientText")
        self.ambient_toggle.setCheckable(True)
        self.ambient_toggle.setFixedSize(56, 26)
        self.ambient_toggle.clicked.connect(self.set_ambient_enabled)
        ambient_row.addWidget(self.ambient_toggle)
        self._style_ambient(False)
        form.addWidget(form_label("背景歌单"), 3, 0)
        form.addWidget(ambient_box, 3, 1)

        pl.addLayout(form)
        left_l.addWidget(player, 1)
        grid.addWidget(left_col, 0, 0)


    def _build_chats(self, root) -> None:
        """两路对话栏：我和大肥鱼（麦克风聊天）/ 大肥鱼和观众（弹幕），各带悬浮按钮与字号。"""
        # 两路对话：我和大肥鱼（麦克风） / 大肥鱼和观众（弹幕），各占一栏，跟上面两栏对齐
        chats = QHBoxLayout()
        chats.setSpacing(14)
        self.chat_views = {}
        self._chat_windows = {"mic": None, "live": None}
        self.float_btns = {}
        for channel, title in (("mic", "我和大肥鱼"), ("live", "大肥鱼和观众")):
            column = QWidget()
            column.setObjectName("column")
            col_box = QVBoxLayout(column)
            col_box.setContentsMargins(0, 0, 0, 0)
            col_box.setSpacing(8)
            # 标题和「悬浮」在白底外面，跟「正在播放」「服务」同一层，不再塞进卡片里
            header = QHBoxLayout()
            header.setSpacing(6)
            label = QLabel(title)
            label.setObjectName("section")
            label.setFixedHeight(22)
            header.addWidget(label)
            header.addStretch(1)
            # 悬浮窗字号：放在「悬浮」按钮左边，两个悬浮窗共用这一份（data/float_style.json）
            try:
                from lib import float_style
                _font_value = float_style.read_font()
            except Exception:  # noqa: BLE001 - 托盘没起来不影响主窗口
                _font_value = 16
            minus = QPushButton("A-")
            minus.setFixedSize(24, 22)
            minus.setObjectName("headerLinkSmall")
            minus.setToolTip("悬浮窗字号小一点")
            minus.clicked.connect(lambda _=False: self._bump_float_font(-1))
            header.addWidget(minus)
            size_label = QLabel(str(_font_value))
            size_label.setFixedSize(24, 22)
            size_label.setAlignment(Qt.AlignCenter)
            size_label.setObjectName("valueSmall")
            header.addWidget(size_label)
            plus = QPushButton("A+")
            plus.setFixedSize(24, 22)
            plus.setObjectName("headerLinkSmall")
            plus.setToolTip("悬浮窗字号大一点")
            plus.clicked.connect(lambda _=False: self._bump_float_font(1))
            header.addWidget(plus)
            self._float_font_labels = getattr(self, "_float_font_labels", [])
            self._float_font_labels.append(size_label)
            button = QPushButton("悬浮")
            button.setObjectName("pill")
            button.setFixedSize(58, 22)  # 固定宽高，换成“收回”也不会跳
            button.setToolTip("拎成独立窗口，再点收回")
            button.clicked.connect(lambda _=False, ch=channel: self.toggle_chat_float(ch))
            header.addWidget(button)
            col_box.addLayout(header)

            card = QFrame()
            card.setObjectName("card")
            card.setMinimumHeight(212)
            box = QVBoxLayout(card)
            box.setContentsMargins(12, 8, 12, 10)
            box.setSpacing(0)
            view = ChatLogView(compact=True, channel=channel, platform="")
            view.setMinimumHeight(80)
            box.addWidget(view, 1)
            col_box.addWidget(card, 1)
            self.chat_views[channel] = view
            self.float_btns[channel] = button
            chats.addWidget(column, 1)
        root.addLayout(chats)


    def _build_setup_banner(self, root) -> None:
        """首次启动自检横幅：有缺项才出现，点右边按钮开向导。

        规格：docs/首次启动与依赖交付方案-2026-11-11.md §10.1
        「有缺失时主界面顶部显示横幅，并自动弹一次向导；全部就绪就不再打扰」。
        """
        self.setup_banner = QFrame()
        self.setup_banner.setObjectName("setupBanner")
        line = QHBoxLayout(self.setup_banner)
        line.setContentsMargins(12, 6, 8, 6)
        line.setSpacing(8)
        self.setup_banner_text = QLabel("")
        self.setup_banner_text.setObjectName("setupBannerText")
        line.addWidget(self.setup_banner_text, 1)
        button = QPushButton("打开向导 →")
        button.setCursor(Qt.PointingHandCursor)
        button.clicked.connect(self.open_setup_wizard)
        line.addWidget(button)
        # 2026-11-13 用户要求：这条提示要能直接关掉，别一直挂着
        close = QPushButton("×")
        close.setCursor(Qt.PointingHandCursor)
        close.setFixedSize(22, 22)
        close.setObjectName("bannerClose")
        close.setToolTip("关闭这条提示（缺的项目或版本变了才会再出现）")
        close.clicked.connect(self.dismiss_setup_banner)
        line.addWidget(close)
        self.setup_banner.setVisible(False)
        root.addWidget(self.setup_banner)

    def _build_footer(self, root) -> None:
        """底栏：四个动作按钮 + 状态文字行 + 今日花费。"""
        footer = QHBoxLayout()
        footer.setSpacing(10)
        # 2026-11-07 用户要求：启动直播在左、启动服务在右，两个按钮换位置
        for text_label, slot in (("启动直播", self.start_stream_now), ("启动服务", self.start_live),
                                 ("全部关闭", self.stop_all), ("重启服务", self.restart_all)):
            button = QPushButton(text_label)
            button.setObjectName("primary" if text_label == "启动直播" else "pill")
            button.setFixedHeight(32)
            button.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
            button.clicked.connect(slot)
            footer.addWidget(button, 1)
        root.addLayout(footer)


        # 状态文字单独一行放按钮下面，长度再变也不挤按钮；前面带加载圈
        status_row = QHBoxLayout()
        status_row.setSpacing(6)
        status_row.setContentsMargins(0, 0, 0, 0)
        # 右边挂「今日花费」，左边放等宽留白：多出来的这一列不会把中间的状态文字挤偏。
        # 用 addSpacing 而不是占位 QWidget：QWidget 会按调色板刷一层灰底，白底上就是一条灰块。
        status_row.addSpacing(112)
        status_row.addStretch(1)
        self.spinner = Spinner(14)
        status_row.addWidget(self.spinner)
        # 2026-11-14：换成带优先级的 StatusBar（动作消息优先于歌单/花费这类背景信息）
        self.status = StatusBar("")
        self.status.setObjectName("muted")
        self.status.setAlignment(Qt.AlignCenter)
        self.status.setFixedHeight(18)
        self.status.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Fixed)
        status_row.addWidget(self.status, 6)
        status_row.addStretch(1)
        # 今日花费：数据来自中台记账服务 /usage/summary，读不到就留空
        self.spend = ClickLabel("")
        self.spend.setObjectName("muted")
        self.spend.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.spend.setFixedSize(112, 18)
        self.spend.setToolTip("今天的模型调用花费（记账服务统计）；点开看明细")
        self.spend.setCursor(Qt.PointingHandCursor)
        self.spend.clicked.connect(self.open_usage_dialog)
        status_row.addWidget(self.spend)
        root.addLayout(status_row)
        # 状态栏这时才建好：启动时补一次实际档位显示，避免 _sync_frequency_lock
        # 在 status 还不存在时直接返回、自动档位一直显示成手动值。启动只显示，不写桌宠配置。
        self._sync_frequency_lock(sync_pet=False)


    def _refresh_cover_state(self) -> None:
        """游戏模式下把翻唱中间层显示成禁用（端口还开着，但策略不让跑）。"""
        row = getattr(self, "_chorus_row", None)
        if row is None:
            return
        needs = missing_path(row.item)
        if needs:
            row.set_blocked(f"未设置「{needs}」：去「设置 → 依赖路径」指一下")
            return
        data = get_json(state.QUEUE + "/cover/status") or {}
        if data.get("cover_allowed") is False:
            row.set_blocked(str(data.get("reason") or "已被游戏模式禁用"))
        else:
            row.button.setEnabled(True)
            row.button.setText("重启")
            row.set_running(service_running(row.item))

    def _resume_ambient(self) -> None:
        """控制台启动时恢复背景歌单（上次「退出程序」暂停过）。

        中台常常比控制台晚十几秒才起来，以前这里只发一次、启动期只等 0.08 秒，
        必然超时丢掉——冷启动后背景歌单一直停着（2026-11-10 用户报「歌单没正常加载」）。
        现在后台重试到中台就绪为止，最多 3 分钟，成功一次就停；
        中台启动时也会自己认「退出时暂停」的标记自动恢复，两边都不依赖对方。
        """
        def work():
            import time
            import urllib.request

            deadline = time.time() + 180
            while time.time() < deadline:
                try:
                    request = urllib.request.Request(
                        state.QUEUE + "/ambient/resume", data=b"{}",
                        headers={"Content-Type": "application/json"}, method="POST")
                    urllib.request.urlopen(request, timeout=2).read()
                    return True
                except OSError:
                    time.sleep(4)
            return False

        def done(result, _error=None):
            if result:
                log.info("背景歌单已恢复")
            else:
                log.info("背景歌单恢复失败：3 分钟没等到中台")

        self._run_bg(work, done)

    def _late_refresh(self) -> None:
        """窗口出来后再补一次音量与游戏模式。

        首帧的请求只等 0.08 秒（中台没起就立刻放弃，不然冷启动要 13 秒），
        那几项会落回默认值；这里按正常超时补回来。

        必须在后台线程拉：中台没起时三个请求串行各等 2 秒，放界面线程就是
        「窗口出来了但拖不动」——用户实测反馈过（2026-11-06）。
        """
        def fetch():
            return {
                "volume": get_json(state.QUEUE + "/volume"),
                "voice": get_json(state.QUEUE + "/volume/voice"),
                "game": get_json(state.QUEUE + "/game/profile"),
            }

        self._run_bg(fetch, self._apply_late_refresh)

    def _apply_late_refresh(self, data, error=None) -> None:
        """后台补拉的结果回主线程再贴到控件上。"""
        data = data or {}
        for slider, key in ((getattr(self, "volume_slider", None), "volume"),
                            (getattr(self, "voice_slider", None), "voice")):
            if slider is None:
                continue
            info = data.get(key) or {}
            if "volume" in info:
                try:
                    slider.blockSignals(True)
                    slider.setValue(int(float(info["volume"]) * 100))
                    slider.blockSignals(False)
                except (TypeError, ValueError):
                    pass
        try:
            box = getattr(self, "game_mode", None)
            info = data.get("game") or {}
            if box is not None and box.count() <= 1 and info.get("profiles"):
                for prof in info["profiles"]:
                    label = str(prof.get("name") or prof.get("id"))
                    if prof.get("needs_calibration"):
                        label += "*"
                    box.addItem(label, str(prof.get("id")))
                idx = box.findData(str(info.get("selected") or "none"))
                if idx >= 0:
                    box.setCurrentIndex(idx)
        except Exception:  # noqa: BLE001, S110 - 读不到就保持「不按游戏」
            pass

    def _finish_window(self) -> None:
        """窗口收尾：定时器接线、尺寸锁定、置顶、托盘、首次自适应与悬浮窗恢复。"""
        self._pending = 0
        # 用量缓存：轮询线程写、界面线程只读；点标题栏余额会把标记置 True，让下一拍立即拉
        self._usage_cache = {}
        self._usage_want_refresh = False
        # 必须接到窗口自己的方法上：接到普通 lambda 上时 Qt 不认为有接收者，
        # 回调会在工作线程里直接跑，碰控件就是随机访问冲突崩溃（2026-11-04 实测）。
        self._bg_ready.connect(self._on_bg_ready)
        self._cover_arrived.connect(self._apply_cover_now)
        # 2026-11-13 用户要求：启动不再自动恢复背景歌单，等用户自己点播放

        # 自检用：设了环境变量就自动弹设置，方便截图核对排版（平时无影响）
        def _maybe_autostart_services() -> None:
            try:
                from lib import settings

                if settings.get("start.auto_services"):
                    self.start_missing()
            except Exception:  # noqa: BLE001, S110 - 自启失败不该影响主界面
                pass

        QTimer.singleShot(3000, _maybe_autostart_services)
        # 首帧为了不卡，所有请求只等 0.08 秒；中台那时没起的话，音量/游戏模式会落回默认值，
        # 窗口出来后再补两次（改滑块值要屏蔽信号，别把用户的设置写回服务端）。
        QTimer.singleShot(900, self._late_refresh)
        QTimer.singleShot(3000, self._late_refresh)
        if os.environ.get("DSH_AUTO_SETTINGS") == "1":
            QTimer.singleShot(1500, self.open_settings_dialog)
        def poll_forever():
            """轮询线程必须活着。

            这条线程负责刷新服务灯、进度、今日花费。以前它一旦抛一次异常就整条死掉，
            之后界面上的服务灯永远是启动时那个样子、数字也不再动——看起来就是「卡死」。
            中台没起的时候第一次 get_json 就会失败，正好踩中。所以外面兜一层，崩了就重启。
            """
            while True:
                try:
                    self._poll_network()
                except Exception:  # noqa: BLE001 - 轮询线程不能因为一次异常就整条死掉
                    time.sleep(1)

        threading.Thread(target=poll_forever, daemon=True).start()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        # 悬浮窗状态轮询：不管谁把它打开/关掉，按钮都要跟着变
        self._float_watch = QTimer(self)
        self._float_watch.setInterval(900)
        self._float_watch.timeout.connect(self._watch_player_float)
        self._float_watch.start()
        self.timer.start(1000)
        # 主题跟着 data/theme.json 走：跟随封面换色或别处改主题时，1 秒内自己换色
        self._theme_watch = QTimer(self)
        self._theme_watch.setInterval(1000)
        self._theme_watch.timeout.connect(self._watch_theme_file)
        self._theme_watch.start()
        self.spin_timer = QTimer(self)
        self.spin_timer.timeout.connect(self._spin_cover)
        self.spin_timer.start(33)
        # 高度按布局算一次并锁死；加个上下限，防止布局还没稳定时算出离谱值
        # 尺寸写死：布局还没稳定时按它算，会算出一个越来越大的值，窗口就会自己长高
        need_h = 924
        need_w = 844
        # 以前用 Qt.Tool（不进任务栏），代价是丢了焦点就找不回来，只能去托盘里翻。
        # 改成普通窗口，任务栏一直有个按钮，点一下就能叫回来；托盘照旧保留。
        self.setWindowFlag(Qt.Tool, False)
        self.setWindowFlag(Qt.FramelessWindowHint, True)
        # 置顶要在窗口显示前就带上：运行中改标志位会重建窗口，肉眼就是闪一下
        if load_pin_flag():
            self.setWindowFlag(Qt.WindowStaysOnTopHint, True)
        self._fixed_width = need_w
        self._fixed_size = QSize(self._fixed_width, need_h)
        self.setFixedSize(self._fixed_size)
        # 托盘图标：工具窗口没有任务栏入口，靠它把控制台叫回来
        try:
            from PySide6.QtWidgets import QMenu, QSystemTrayIcon
            self.tray = QSystemTrayIcon(self._app_icon(), self)
            self.tray.setToolTip("大肥鱼直播控制台")
            menu = QMenu()
            # 音乐控制放最上面：用户反馈「托盘里找不到能控制音乐的地方」，
            # 每次都要把主窗口叫出来再点按钮，很别扭（2026-11-07）。
            menu.addAction("播放 / 暂停", self.toggle_pause)
            menu.addAction("上一首", self.prev_song)
            menu.addAction("下一首", self.next_song)
            menu.addSeparator()
            menu.addAction("显示控制台", self._show_from_tray)
            menu.addAction("退出程序", self._quit_app)
            self.tray.setContextMenu(menu)
            self.tray.activated.connect(lambda reason: self._show_from_tray()
                                        if reason == QSystemTrayIcon.Trigger else None)
            # 显示完窗口再挂图标：开机自启时托盘还没准备好，show() 会静默失败，
            # 表现就是「托盘图标又不见了」。延迟挂 + 定时检查，丢了就重新挂上。
            self.tray.show()
            # 打日志而不是 print：打包版是 windowed，stdout 是 None，print 出来的东西
            # 根本看不到（托盘没起来时排查过一轮，2026-11-06）。
            log.info("托盘图标已挂：可用=%s 可见=%s",
                     QSystemTrayIcon.isSystemTrayAvailable(), self.tray.isVisible())
            QTimer.singleShot(0, self._keep_tray)
            QTimer.singleShot(1200, self._keep_tray)
            self._tray_watch = QTimer(self)
            self._tray_watch.setInterval(15000)
            self._tray_watch.timeout.connect(self._keep_tray)
            self._tray_watch.start()
        except Exception as error:  # noqa: BLE001 - 托盘没起来不影响主窗口
            log.warning("托盘图标没起来：%s", error)

        QTimer.singleShot(50, self._fit_cover)
        QTimer.singleShot(300, self._fit_once)
        # 窗口摆好之后再恢复悬浮窗：启动就弹窗会抢焦点，也赶不上窗口位置
        QTimer.singleShot(1400, self._restore_floats)


