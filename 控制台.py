"""直播控制台：两栏布局（播放器 / 服务 + 桌宠 + 直播设置），开关状态读回真实值再显示。

左栏播放器，右栏服务 + 桌宠设置 + 直播设置，底部一排操作按钮。
"""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request

from lib import apppaths
from PySide6.QtCore import (
    QEvent,
    QRectF,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QGuiApplication,
    QImage,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QStyle,
    QVBoxLayout,
    QWidget,
)

# 可写目录：打包版是 exe 所在目录，data/ 落这里（绝不能写进 _internal）
HERE = apppaths.app_dir()


def _swallowed(context: str = "") -> None:
    """被吞掉的异常至少留下位置：# noqa 只是让检查闭嘴，出事要查得到。

    2026-11-14：控制台里 30 多处 `except Exception: pass`，抖音采集那次就是被这种
    写法吃掉错误、日志里一个字都没有。这里统一记到 data/console_swallowed.log，
    只记位置和上下文，不记异常内容（可能含 cookie）。
    """
    try:
        import traceback

        frame = traceback.extract_stack()[-3]
        name = os.path.basename(str(frame.filename))
        stamp = time.strftime("%Y-%m-%d %H:%M:%S")
        line = f"{stamp} {name}:{frame.lineno} {context}\n"
        with open(os.path.join(HERE, "data", "console_swallowed.log"), "a",
                  encoding="utf-8") as handle:
            handle.write(line)
    except Exception:  # noqa: BLE001 - 记痕迹本身失败也不能影响主流程
        _swallowed("except 块")


# 崩溃时把 Python 栈写到文件：Qt 层的访问冲突光看代码定不了位（2026-11-04 切播放方式崩溃）
try:
    from lib.crashlog import install as _install_crashlog
    _install_crashlog("console", os.path.join(HERE, "data", "console_fault.log"))
except ImportError:
    _swallowed("except 块")
# 一律用 python.exe 起服务：pythonw 没有控制台，窗口里什么都看不到
# 服务清单与小工具搬到 console_helpers.py（P7 第 2 步）；再导出，旧引用不用改
import config
import console_state as state
from lib import theme
from console_helpers import (  # noqa: F401
    SERVICES,
    STOP_PORTS,
    _desktop_icon,
    get_json,
    launch_console,
    launch_terminal_ps,
    load_autostart,
    load_desktop_enabled,
    load_mic_enabled,
    load_mic_reply_all,
    load_reply_voice,
    log_action,
    missing_path,
    post,
    post_json,
    save_mic_enabled,
    save_reply_voice,
    set_autostart,
    set_mic_reply_all,
)
from lib import settings
from logger import get_logger

log = get_logger("console")  # 只打运行事实；界面上的动作另走 log_action
ATALL_PAYLOAD = "__atall__"  # 勾选弹窗里「@全体成员」的占位值，不是程序路径
CFG = config.load()
QUEUE = CFG.get("hub_url", "http://127.0.0.1:8897")
MEDIA = QUEUE  # 已并入中台，同一端口
# 拆出去的 mixin 读 console_state 里这一份（P7 第 4 步）
state.sync_runtime(queue=QUEUE, media=MEDIA)

# 和 D:\QQBOT\启动\start.ps1 共用一份服务路径配置（存在就以它为准）




# 运行态与小工具搬到 console_state.py（P7 第 1b 步）；再导出，旧引用不用改
from console_state import (  # noqa: F401
    LIVE_PLATFORM_LABELS,
    LIVE_SETTING_KEYS,
    LIVE_TOGGLE_LABELS,
    PIN_FILE,
    THEME_COLORS,
    _kill_tree,
    _read_json,
    _write_json,
    kill_marker,
    kill_port,
    load_commentary,
    load_pin_flag,
    load_screen_vision,
    load_theme,
    load_window_pos,
    port_open,
    process_running,
    save_pin_flag,
    save_theme,
    save_window_pos,
    service_running,
    wait_port_closed,
)

THEME = load_theme()
state.sync_runtime(theme=THEME)
ACCENT = str(THEME.get("accent") or theme.accent() or THEME_COLORS["初音绿"])
APPEARANCE = str(THEME.get("appearance") or theme.appearance())
RESOLVED = theme.resolve(APPEARANCE)
BG_IMAGE = str(THEME.get("bg_image") or "")
COVER_MODE = str(THEME.get("cover_mode") or "square")
CARD_ALPHA = int(THEME.get("card_alpha", 255))       # 白底透明度；0 是合法值（全透明）
CHAT_FONT = float(THEME.get("chat_font") or 18)       # 记事本字号

# 主题值同步一份到 console_state：拆出去的控件读的是那一份（P7）
state.apply(accent=ACCENT, card_alpha=CARD_ALPHA, chat_font=CHAT_FONT,
            cover_mode=COVER_MODE, bg_image=BG_IMAGE, appearance=APPEARANCE)

# 下拉箭头按包内路径解析：以前这里写死作者机器的 D:/PYMSS-RVC/...，
# 换台机器箭头不显示、每轮还打一条「找不到文件」（2026-11-11 纯净部署实测）。
try:
    from lib import apppaths as _apppaths

    _DOWN_ICON = (os.path.join(_apppaths.res_dir(), "assets", "icons", "down.svg")
                  .replace("\\", "/"))
except Exception:  # noqa: BLE001 - 解析不到就留空，Qt 用系统自带箭头
    _DOWN_ICON = ""


def style_qss(palette: dict | None = None, accent: str | None = None,
              card_alpha: int | None = None, font: str | None = None) -> str:
    """主窗口样式：颜色全部来自语义令牌，换主题只重新生成这一份。

    hover / pressed / selected 都用强调色混色或强调色上的文字色，不再写死某个蓝；
    标题栏、QMenu、QToolTip、下拉弹层、滚动条都在这里，apply_theme 不会再丢。
    """
    from lib import theme as _theme

    p = palette or _theme.palette(state.RESOLVED, accent or ACCENT, card_alpha)
    accent_value = str(accent or p["accent"])
    on_accent = p["accent_on"]
    accent_text = p["accent_text"]
    hover_accent = _theme.blend(accent_value, "#000000", 0.12)
    pressed_accent = _theme.blend(accent_value, "#000000", 0.22)
    close_on = _theme.accent_on(p["danger"])
    family = str(font or _theme.font_name() or "Alibaba PuHuiTi")
    return f"""
QWidget {{ background: {p['window']}; color: {p['text']}; font-family: "{family}", "Microsoft YaHei"; font-size: 12pt; }}
QLabel {{ background: transparent; }}
QFrame#card {{ background: {p['card']}; border: 1px solid {p['border']}; border-radius: 14px; }}
QFrame#card QWidget {{ background: transparent; }}
QWidget#column, QWidget#titleBar, QWidget#rootWindow {{ background: transparent; }}
QLabel#song {{ font-size: 16pt; font-weight: 400; }}
QLabel#muted {{ color: {p['muted']}; font-size: 12pt; }}
QLabel#lyric {{ color: {accent_text}; font-size: 12pt; }}
QLabel#section {{ color: {p['muted']}; font-size: 12pt; font-weight: 400; }}
QPushButton#sectionBtn {{ color: {p['muted']}; font-size: 10pt; font-weight: 400; text-align: left; padding: 2px 0px; }}
QLabel#name {{ font-size: 13.5pt; font-weight: 500; }}
QLabel#desc {{ color: {p['faint']}; font-size: 10pt; }}
QPushButton {{ background: transparent; border: none; color: {accent_text}; font-size: 12pt; padding: 4px; }}
QPushButton:hover {{ color: {p['text']}; }}
QPushButton:pressed {{ color: {p['muted']}; }}
QPushButton:disabled {{ color: {p['disabled']}; }}
QSlider {{ min-height: 24px; background: transparent; }}
QSlider::groove:horizontal {{ height: 6px; background: {p['disabled_bg']}; border-radius: 2px; }}
QSlider::handle:horizontal {{ width: 16px; height: 16px; margin: -6px 0; border-radius: 8px; background: {accent_value}; }}
QSlider::sub-page:horizontal {{ background: {accent_value}; border-radius: 3px; }}
QToolButton#transport {{
    background: {p['button']};
    border: 1px solid {p['button_border']};
    border-radius: 10px;
}}
QToolButton#transport:hover {{
    background: {p['button_hover']};
}}
QComboBox {{
    background: {p['input']};
    border: 1px solid {p['input_border']};
    border-radius: 8px;
    padding: 0 26px 0 10px;
    font-size: 12pt;
    color: {p['input_text']};
    min-height: 28px;
}}
QComboBox:hover {{
    border-color: {p['faint']};
}}
QComboBox:disabled {{
    color: {p['disabled']};
    background: {p['disabled_bg']};
    border-color: {p['border']};
}}
QComboBox::drop-down {{
    border: none;
    width: 22px;
    subcontrol-origin: padding;
    subcontrol-position: center right;
}}
QComboBox::down-arrow {{
    image: url({_DOWN_ICON});
    width: 10px;
    height: 10px;
}}
QComboBox QAbstractItemView {{
    background: {p['popup']};
    border: 1px solid {p['popup_border']};
    padding: 4px;
    margin: 0px;
    outline: none;
    selection-background-color: {p['accent_soft']};
    selection-color: {p['text']};
    font-size: 12pt;
}}
/* 容器自己透明，圆角底色由 _RoundedPopupBG 在 Paint 时手画 */
QComboBoxPrivateContainer {{
    background: transparent;
    border: none;
    margin: 0px;
}}
/* 下拉项很少，不需要滚动条；不隐藏的话右边会露出一条灰黑条 */
QComboBox QAbstractItemView QScrollBar:vertical {{
    width: 0px;
    background: transparent;
    border: none;
}}
/* 选项自己别再铺色块，否则圆角外面会露出方角 */
QComboBox QAbstractItemView::item {{
    background: transparent;
    color: {p['popup_text']};
    min-height: 26px;
    padding: 2px 8px;
}}
QComboBox QAbstractItemView::item:selected {{
    background: {p['accent_soft']};
    color: {p['text']};
}}
/* Stepper 的 QLineEdit / #stepperButton：与对话框 dialog_qss 使用同一套令牌和规则。
   主窗卡片里有一条更具体的“卡片内控件透明”规则，所以这里同时写出卡片作用域。 */
QLineEdit, QFrame#card QLineEdit {{
    background: {p['input']};
    border: 1px solid {p['input_border']};
    border-radius: 9px;
    padding: 0 9px;
    font-size: 12pt;
    color: {p['input_text']};
    min-height: 30px;
    max-height: 30px;
}}
QLineEdit:hover, QFrame#card QLineEdit:hover {{ border-color: {p['accent_tint']}; }}
QLineEdit:focus, QFrame#card QLineEdit:focus {{ border-color: {accent_value}; }}
QLineEdit:disabled, QFrame#card QLineEdit:disabled {{
    color: {p['disabled']};
    background: {p['disabled_bg']};
    border-color: {p['border']};
}}
QPushButton#stepperButton, QFrame#card QPushButton#stepperButton {{
    background: {p['button']};
    border: 1px solid {p['button_border']};
    border-radius: 9px;
    padding: 0;
    min-height: 30px;
    max-height: 30px;
}}
QPushButton#stepperButton:hover, QFrame#card QPushButton#stepperButton:hover {{
    background: {p['button_hover']};
}}
QPushButton#stepperButton:disabled, QFrame#card QPushButton#stepperButton:disabled {{
    background: {p['disabled_bg']};
    border-color: {p['border']};
}}
QPushButton#transport {{ background: {p['button']}; border: 1px solid {p['button_border']}; border-radius: 10px;
                        color: {accent_text}; font-size: 12pt; padding: 0px; }}
QPushButton#circle:hover {{ background: {p['button_hover']}; }}
QPushButton#pill {{ background: {p['button']}; color: {p['button_text']}; border-radius: 10px; font-size: 10pt; min-height: 22px; padding: 1px 8px; }}
QPushButton#pill:hover {{ background: {p['button_hover']}; }}
QPushButton#primary {{ background: {accent_value}; color: {on_accent}; border-radius: 14px; font-size: 12pt;
                      font-weight: 400; min-height: 32px; padding: 0px 16px; }}
QPushButton#primary:pressed {{ background: {pressed_accent}; }}
QPushButton#primary:hover {{ background: {hover_accent}; }}
QPushButton#ghost {{ color: {accent_text}; font-size: 12pt; min-height: 26px; }}
QPushButton#pill {{ background: {p['button']}; border: 1px solid {p['button_border']}; border-radius: 13px;
                   color: {p['button_text']}; font-size: 12pt; min-height: 24px; padding: 0px 10px; }}
QPushButton#step {{ background: {p['input']}; border: 1px solid {p['input_border']}; border-radius: 13px;
                   color: {p['input_text']}; font-size: 13pt; padding: 0px; min-height: 0px; }}
QPushButton#pill:checked {{ background: {accent_value}; color: {on_accent}; border-color: {accent_value}; }}
QCheckBox {{ font-size: 12pt; spacing: 8px; }}
QCheckBox::indicator {{ width: 36px; height: 20px; border-radius: 10px; background: {p['disabled_bg']}; }}
QCheckBox::indicator:checked {{ background: {accent_value}; }}
QLabel#windowTitle {{ color: {p['muted']}; font-size: 14pt; }}
QLabel#titleMeta {{ color: {p['faint']}; font-size: 11pt; background: transparent; }}
QLabel#danger {{ color: {p['danger']}; font-size: 11pt; background: transparent; }}
QPushButton#windowPin {{ background: {p['button']}; border: none; border-radius: 12px; }}
QPushButton#windowPin:hover {{ background: {p['button_hover']}; }}
QPushButton#windowPin:pressed {{ background: {p['button_pressed']}; }}
QPushButton#windowPin:checked {{ background: {p['accent_soft']}; }}
QPushButton#livePlatformChip {{
    background: transparent;
    border: none;
    padding: 0 2px;
    font-size: 12pt;
    color: {p['text']};
}}
QPushButton#livePlatformChip:hover {{
    color: {accent_text};
}}
QPushButton#windowTheme {{ background: {p['button']}; border: none; border-radius: 12px;
                          color: {p['muted']}; font-size: 12pt; }}
QPushButton#windowTheme:hover {{ background: {p['button_hover']}; color: {p['text']}; }}
QPushButton#windowTheme:pressed {{ background: {p['button_pressed']}; }}
QPushButton#windowClose {{ background: {p['button']}; border: none; border-radius: 12px;
                          color: {p['muted']}; font-size: 13pt; }}
QPushButton#windowClose:hover {{ background: {p['danger']}; color: {close_on}; }}
QPushButton#windowClose:pressed {{ background: {_theme.blend(p['danger'], '#000000', 0.18)}; color: {close_on}; }}
/* 右键菜单/悬停提示：不写样式时是系统默认观感，在半透明窗口上会糊成一片 */
QMenu {{
    background: {p['menu']};
    border: 1px solid {p['menu_border']};
    border-radius: 8px;
    padding: 6px;
}}
QMenu::item {{
    padding: 6px 20px 6px 14px;
    border-radius: 6px;
    color: {p['menu_text']};
    font-size: 11pt;
}}
QMenu::item:selected {{
    background: {p['menu_hover']};
    color: {p['menu_hover_text']};
}}
QMenu::separator {{
    height: 1px;
    background: {p['border']};
    margin: 4px 8px;
}}
QToolTip {{
    background: {p['tooltip']};
    color: {p['tooltip_text']};
    border: 1px solid {p['tooltip_border']};
    border-radius: 6px;
    padding: 6px 8px;
    font-size: 11pt;
}}
QListWidget {{
    background: {p['list_bg']};
    color: {p['text']};
    border: 1px solid {p['border']};
    border-radius: 9px;
    outline: none;
}}
QListWidget::item {{ color: {p['text']}; padding: 4px 6px; }}
QListWidget::item:hover {{ background: {p['list_hover']}; }}
QListWidget::item:selected {{ background: {p['list_selected']}; color: {p['list_selected_text']}; }}
QPushButton#headerLink {{ font-size: 12pt; font-weight: 500; color: {p['muted']};
                          background: transparent; border: none; padding: 0; }}
QPushButton#headerLink:hover {{ color: {p['text']}; }}
QPushButton#headerLinkSmall {{ font-size: 10pt; font-weight: 500; color: {p['muted']};
                               background: transparent; border: none; padding: 0; }}
QPushButton#headerLinkSmall:hover {{ color: {p['text']}; }}
QLabel#valueSmall {{ font-size: 10pt; color: {p['muted']}; background: transparent; }}
QFrame#setupBanner {{ background: {p['warning_bg']}; border: 1px solid {p['warning_border']};
                      border-radius: 10px; }}
QLabel#setupBannerText {{ font-size: 10.5pt; color: {p['warning']}; background: transparent; }}
QPushButton#bannerClose {{ border: none; background: transparent; font-size: 13pt;
                           color: {p['warning']}; padding: 0; }}
QPushButton#bannerClose:hover {{ color: {p['text']}; }}
""" + _theme.scrollbar_qss(state.RESOLVED, accent_value)


STYLE = style_qss(theme.palette(state.RESOLVED, ACCENT, CARD_ALPHA))


def app_chrome_qss(palette: dict | None = None) -> str:
    """应用级兜底：QToolTip / QMenu 是独立顶层窗口，不吃主窗口样式表。"""
    p = palette or theme.palette(state.RESOLVED, ACCENT, CARD_ALPHA)
    return (
        f"QToolTip {{ background:{p['tooltip']}; color:{p['tooltip_text']};"
        f" border:1px solid {p['tooltip_border']}; border-radius:6px; padding:6px 9px;"
        " font-size:11pt; font-family:'Alibaba PuHuiTi','Microsoft YaHei'; }"
        f"QMenu {{ background:{p['menu']}; color:{p['menu_text']};"
        f" border:1px solid {p['menu_border']}; padding:6px; }}"
        f"QMenu::item {{ padding:5px 18px; border-radius:5px; color:{p['menu_text']}; }}"
        f"QMenu::item:selected {{ background:{p['menu_hover']};"
        f" color:{p['menu_hover_text']}; }}"
    )


# 方法分组搬到 console_mixins.py（P7 第 4 步）；Console 继承它们
# 两个平台各存一份：抖音按钻石计价，B站按电池计价，默认值也不一样
# 两边共用一套直播设置：改任意一边，另一边的文件也跟着写同样值。
# 文件还是按平台存两份，适配器和旧数据不用改；界面上只呈现一份。
# 状态栏里用的中文名：开关一动就把「现在实际是什么状态」写到底部
# 对话框搬到 console_dialogs.py（P7 第 3 步）；再导出，旧引用不用改
from console_dialogs import (
    SaveDialog,
    ThemeDialog,
)

# 图标搬到 console_icons.py（P7 拆分第一步）；从这里再导出，旧引用不用改
from console_icons import (  # noqa: F401
    ICON_DIR,
    bilibili_icon,
    clothes_icon,
    douyin_icon,
    eye_icon,
    pin_icon,
    settings_icon,
    svg_icon,
)
from console_layout import LayoutMixin
from console_mixins import FloatMixin, PlatformMixin, PlaybackMixin, SettingsMixin

# 控件搬到 console_widgets.py（P7 第 1c 步）；再导出，旧引用不用改
from console_widgets import (  # noqa: F401
    CoverBadge,
    ElidedLabel,
    NoWheelCombo,
    ScrollingLabel,
    ServiceRow,
    Spinner,
    TitleBar,
    ToggleSwitch,
    _PickRow,
    _RoundedPopupBG,
    _section_font,
    install_rounded_popup,
)


def _app_icon(path: str):
    """取程序自己的图标（exe / 快捷方式都行）；取不到返回 None，弹窗就不放图标。"""
    try:
        from PySide6.QtCore import QFileInfo
        from PySide6.QtWidgets import QFileIconProvider

        icon = QFileIconProvider().icon(QFileInfo(path))
        return None if icon.isNull() else icon
    except Exception:  # noqa: BLE001 - 取不到图标不影响开播
        return None


class Console(PlaybackMixin, FloatMixin, SettingsMixin, PlatformMixin, LayoutMixin, QWidget):
    _bg_ready = Signal(object, object, object)  # (回调, 结果, 异常)
    _cover_arrived = Signal()  # 封面在线程里取到，回主线程再往控件上贴
    def __init__(self):
        super().__init__()
        self.setWindowTitle("大肥鱼直播控制台")
        # 是否跟着歌曲封面换主题色（主题设置里的开关，存在 theme.json）
        self._follow_cover = bool(THEME.get("follow_cover"))
        for icon in ("assets/icon.ico", "icon.ico"):
            icon_path = os.path.join(apppaths.res_dir(), icon)
            if os.path.isfile(icon_path):
                from PySide6.QtGui import QIcon
                self.setWindowIcon(QIcon(icon_path))
                break
        self.setAutoFillBackground(True)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setObjectName("rootWindow")
        self.setAttribute(Qt.WA_StyledBackground, False)
        palette = self.palette()
        palette.setColor(QPalette.Window, QColor(state.tokens()["window"]))
        self.setPalette(palette)
        self._theme_signature = theme.signature()
        self.setStyleSheet(STYLE)
        try:
            from PySide6.QtGui import QIcon
            app_icon = QIcon(os.path.join(apppaths.res_dir(), "assets", "icon.png"))
            if not app_icon.isNull():
                from PySide6.QtWidgets import QApplication as _QApp
                _QApp.setWindowIcon(app_icon)
                self.setWindowIcon(app_icon)
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        self._bg_pixmap = QPixmap(BG_IMAGE) if BG_IMAGE and os.path.isfile(BG_IMAGE) else None
        screen = QGuiApplication.primaryScreen().availableGeometry()
        self.resize(int(screen.width() * 0.5), int(screen.height() * 0.5))
        saved = load_window_pos()
        if saved:
            self.move(*self._clamp_pos(saved[0], saved[1]))
        self._now = {"song": "", "artist": "", "paused": False, "playing": None, "offset": 0}
        self._lyrics = []
        self._trans = []
        self._lyric_song = ""
        self._lyric_start = 0.0
        self._art_task = ""
        self._cover_key = ""
        self._cover_task = ""
        self._cover_image_task = ""
        self._cover_image = None
        self._cover_source = None
        self._cover_cache = {}
        self._cover_try = 0.0

        root = QVBoxLayout(self)
        root.setContentsMargins(14, 14, 14, 14)
        root.setSpacing(8)
        self.titlebar = TitleBar("大肥鱼直播控制台", self, self.open_theme_dialog,
                                  self.open_settings_dialog, self.refresh_usage_now)
        root.addWidget(self.titlebar)
        # 首次启动自检横幅（有缺项才显示）
        self._build_setup_banner(root)
        # 恢复上次的置顶状态（置顶开关写 data/window_pin.json）
        if load_pin_flag():
            self.titlebar.pin_btn.setChecked(True)

        # 两列用网格排，标题、卡片上下对齐，避免各排各的
        grid = QGridLayout()
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(8)

        self._build_left_card(grid)

        self._build_right_panel(grid)

        root.addLayout(grid, 1)

        self._build_chats(root)

        self._build_footer(root)

        self._finish_window()

    def nativeEvent(self, event_type, message):
        """收到「主题变了」广播就立刻换色（和悬浮窗同一刻，不等 1 秒轮询）。"""
        try:
            from lib import theme_bus

            if theme_bus.is_theme_message(message):
                self._watch_theme_file()
                return True, 0
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        return super().nativeEvent(event_type, message)

    def _keep_tray(self) -> None:
        """托盘图标丢了就重新挂：资源管理器重启、开机时 shell 还没起好都会丢。"""
        tray = getattr(self, "tray", None)
        if tray is None:
            return
        try:
            from PySide6.QtWidgets import QSystemTrayIcon
            if not QSystemTrayIcon.isSystemTrayAvailable():
                return
            if not tray.isVisible():
                tray.show()
                log_action("托盘图标丢了，重新挂上", True)
        except Exception:  # noqa: BLE001
            _swallowed("except 块")

    # 服务
    def _refresh_rows(self, states: dict) -> None:
        for row in self.rows:
            row.set_running(states.get(row.item["id"], False))


    def start_live(self):
        """启动服务：弹窗勾选要启动哪些（默认全选），后台按优先级启动并显示进度。"""
        if getattr(self, "_starting", False):
            # 连点两下会同时跑两轮，把服务起成两份（实测过）
            self._set_status("正在启动服务…")
            return
        from console_helpers import missing_path, start_order

        ordered = start_order()
        chosen = self._pick_items("启动哪些服务", [(item["name"], item["id"]) for item in ordered])
        if not chosen:
            return
        selected = [item for item in ordered
                    if item["id"] in chosen and not service_running(item)]
        # 2026-11-12 用户要求：没装的依赖不能把启动卡住。
        # 以前所有选中的项都算进「等待就绪」，缺依赖的那几个永远起不来，
        # 于是整个流程死等 180 秒，看着像卡死。现在先分流：
        # 缺路径的直接跳过并在状态栏说清楚，只等真能起来的。
        pending, skipped = [], []
        for item in selected:
            miss = missing_path(item)
            if miss:
                skipped.append((item["name"], miss))
            else:
                pending.append(item)
        if skipped:
            names = "、".join(name for name, _ in skipped)
            self._set_status(f"{names} 未安装，已跳过（去「设置 → 依赖路径」可以补上）")
            log_action("启动服务", True, f"跳过未安装：{names}")
        if not pending:
            if not skipped:
                self._set_status("选中的服务都在运行")
            return
        self._starting = True
        self._start_services(pending, self._clear_starting)

    def _clear_starting(self, _states=None, _error=None) -> None:
        self._starting = False

    def _start_services(self, pending: list, on_done=None) -> None:
        """后台按顺序启动一批服务，并在底部状态行显示「启动中 3/6：中台✓ 网易云…」。

        以前只有一句「正在启动服务…」，用户不知道卡在哪、谁没起来（2026-11-10 反馈）。
        """
        if not pending:
            self._set_status("服务都在运行")
            return
        info = {
            "total": len(pending),
            "names": [(item["id"], item["name"]) for item in pending],
            "ready": set(),
            "started": time.time(),
        }
        self._boot_progress = info
        self._set_status("正在启动服务…")

        def work():
            for item in pending:
                try:
                    item["start"]()
                except Exception:  # noqa: BLE001
                    _swallowed("except 块")
                time.sleep(0.6)
            # 2026-11-12：不再死等 180 秒。总上限 90 秒，并且连续 20 秒没有
            # 新增就绪就提前收工——缺依赖/起不来的服务不该拖住整个启动。
            deadline = time.time() + 90
            last_ready, last_change = 0, time.time()
            while time.time() < deadline:
                states = self._collect_states()
                info["ready"] = {item_id for item_id, _name in info["names"] if states.get(item_id)}
                if len(info["ready"]) >= info["total"]:
                    break
                if len(info["ready"]) != last_ready:
                    last_ready, last_change = len(info["ready"]), time.time()
                elif time.time() - last_change > 20:
                    break
                time.sleep(1.5)
            return self._collect_states()

        def done(states, error):
            self._refresh_rows(states or {})
            elapsed = int(time.time() - info["started"])
            ready = len(info.get("ready") or ())
            if getattr(self, "_boot_progress", None) is info:
                self._boot_progress = None
            if ready >= info["total"]:
                self._set_status(f"服务已就绪（{elapsed} 秒）")
            else:
                self._set_status(f"服务启动：{ready}/{info['total']} 就绪，其余没起来（看 data/runtime.log）")
            log_action("启动服务", error is None, str(error or "")[:60])
            if on_done is not None:
                on_done(states, error)

        self._run_bg(work, done)

    def _render_boot_progress(self) -> None:
        """状态行画启动进度（_tick 每秒调一次）。"""
        info = getattr(self, "_boot_progress", None)
        if not info:
            return
        names = info.get("names") or []
        ready = info.get("ready") or set()
        elapsed = int(time.time() - info.get("started", time.time()))
        parts = [f"{name}{'✓' if item_id in ready else '…'}" for item_id, name in names]
        self._set_status(f"启动中 {len(ready)}/{len(names)}（{elapsed} 秒）：" + " ".join(parts))

    @staticmethod
    def _open_program(path: str) -> None:
        """打开一个程序：exe 用 Popen 带上自己的工作目录，快捷方式/批处理走 ShellExecute。

        OBS 便携版从别的目录启动会弹「Failed to find locale/en-US.ini」——
        它按工作目录找 locale；os.startfile 没法指定工作目录，所以 exe 走 Popen。
        """
        if path.lower().endswith(".exe"):
            subprocess.Popen([path], cwd=os.path.dirname(path) or None)
            return
        os.startfile(path)

    def _launch_targets(self, mode: str) -> list:
        """按直播模式给开播要启动的程序：[(名字, 路径)]。

        单平台只给对应平台 + OBS；双平台给抖音 + B站 + OBS。
        """
        targets = []
        if mode in ("douyin", "both"):
            path = str(settings.get("path.douyin_app") or "").strip()
            if path:
                targets.append(("抖音直播伴侣", path))
        if mode in ("bilibili", "both"):
            path = str(settings.get("path.bilibili_app") or "").strip()
            if path:
                targets.append(("哔哩哔哩直播姬", path))
        obs = str(settings.get("path.obs_exe") or "").strip()
        if obs:
            targets.append(("OBS", obs))
        return targets

    def _pick_items(self, title: str, items: list) -> list:
        """通用勾选弹窗：items 是 [(名字, 数据)]，返回选中的数据；取消返回空。"""
        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.setFixedSize(560, 380)
        from console_shell import attach_card_shell, dialog_header, dialog_qss

        attach_card_shell(dialog)
        dialog.setStyleSheet(dialog_qss())
        box = QVBoxLayout(dialog)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(10)
        box.addLayout(dialog_header(dialog, title, "默认全选，可按需取消"))
        listing = QListWidget()
        for name, payload in items:
            item = QListWidgetItem(str(name))
            item.setData(Qt.UserRole, payload)
            if isinstance(payload, str) and os.path.isfile(payload):
                icon = _app_icon(payload)
                if icon is not None:
                    item.setIcon(icon)
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked)
            listing.addItem(item)
        box.addWidget(listing, 1)
        row = QHBoxLayout()
        row.addStretch(1)
        cancel = QPushButton("取消")
        cancel.clicked.connect(dialog.reject)
        ok = QPushButton("确定")
        ok.clicked.connect(dialog.accept)
        row.addWidget(cancel)
        row.addWidget(ok)
        box.addLayout(row)
        try:
            accepted = dialog.exec() == QDialog.Accepted
            selected = ([listing.item(i).data(Qt.UserRole) for i in range(listing.count())
                        if listing.item(i).checkState() == Qt.Checked]
                       if accepted else [])
        finally:
            dialog.deleteLater()
        return selected

    def _pick_launch_targets(self, targets: list):
        """开播前选要启动哪些程序（抖音/B站/OBS，带应用图标），外加「@全体成员」。

        返回 (选中的 [(名字, 路径)], 是否 @全体)。@全体 只是个占位值，
        不能当程序路径塞进 _open_program。
        """
        items = list(targets) + [("@全体成员", ATALL_PAYLOAD)]
        chosen = self._pick_items("开播要启动哪些", items)
        atall = ATALL_PAYLOAD in chosen
        by_path = {str(path): name for name, path in targets}
        picked = [(by_path.get(str(item), str(item)), item)
                  for item in chosen
                  if item != ATALL_PAYLOAD]
        return picked, atall

    def start_stream_now(self):
        """启动直播：打开直播软件 → 按优先级补服务（带进度）→ 等 QQ 连上再发开播通知。

        直播模式取 self._live_mode（属性，由 _refresh_live_mode 每 5 秒同步中台）；
        不能写成 self._live_mode()——同名方法早被这个属性盖掉了，一点就 TypeError。

        2026-11-10 改两处：
        - 不再套一次 start_live()（会再弹一个「启动哪些服务」），直接按优先级补缺的服务；
        - 开播通知不再「写完就算」：QQ 适配器要 60 秒左右才连上，插件只重试 3 次（9 秒）
          就把这次通知当发过扔掉（14:02/14:04 两次 ApiNotAvailable 就是这么丢的）。
          现在交给 _notify_on_stream_start，等 QQ 连上再写，结果写在状态行。
        """
        targets = self._launch_targets(self._live_mode)
        if targets:
            chosen, atall = self._pick_launch_targets(targets)
            if not chosen and not atall:
                return
        else:
            chosen, atall = [], True
            self._set_status("还没配开播路径：只起服务 + 发开播通知")
        started, failed = [], []
        for name, path in chosen:
            try:
                self._open_program(path)
                started.append(name)
            except Exception:  # noqa: BLE001 - 单个失败不影响其它
                failed.append(name)
        if chosen:
            message = f"已启动 {len(started)} 个程序"
            if failed:
                message += f"，失败：{'、'.join(failed)}"
            self._set_status(message)
        self.start_missing()
        self._notify_on_stream_start(bool(atall))

    def _notify_on_stream_start(self, atall: bool) -> None:
        """写开播通知，并盯 live_notice_seen.json 确认插件真的发出去了。

        为什么用文件闭环：插件只重试 3 次（每次 3 秒），而 QQ 适配器冷启动要 60 秒上下。
        这里每 20 秒把通知的 at 刷新一次（最多 9 轮 ≈ 3 分钟），QQ 什么时候连上，
        插件下一轮就会读到新 at 并发送；发送成功后插件写 seen.at，我们立刻收手，
        不会重复发。整个过程不改插件任何东西。
        """
        text = str(settings.get("account.live_notice_text") or "").strip()
        groups = str(settings.get("account.live_notice_group") or "").strip()
        if not text or not groups:
            self._notice_state = "开播通知：没填群号或内容，跳过"
            self._set_status(self._notice_state)
            return
        data_dir = os.path.join(state.HERE, "data")

        def work():
            from lib import live_notice

            return live_notice.deliver(
                data_dir, text, groups, bool(atall),
                on_state=lambda msg: setattr(self, "_notice_state", msg))

        def done(result, error):
            self._notice_state = str(error or result or "开播通知：未知结果")
            self._set_status(self._notice_state)
            log_action("开播通知", "已发出" in self._notice_state, self._notice_state)

        self._run_bg(work, done)

    def restart_service(self, item):
        """单个服务：先把它（含子进程、旧标签）停干净，再拉一个新标签。"""
        busy = getattr(self, "_restarting", set())
        if item["id"] in busy:
            return
        busy.add(item["id"])
        self._restarting = busy
        self._set_status(f"正在重启 {item['name']}…")

        def work():
            try:
                if item.get("port"):
                    kill_port(item["port"])
                if item.get("marker"):
                    kill_marker(item["marker"], loose=bool(item.get("marker_loose")))
                if item.get("port"):
                    wait_port_closed(item["port"])
                time.sleep(0.3)
                item["start"]()
                return self._collect_states()
            finally:
                busy.discard(item["id"])

        def done(states, error):
            if error is not None:
                self._set_status(f"{item['name']} 重启失败：{error}")
            else:
                self._set_status(f"{item['name']} 已重启")
            self._refresh_rows(states or {})

        self._run_bg(work, done)

    def restart_all(self):
        """重启服务：弹窗勾选要重启哪些（默认全选），先停再按启动顺序拉起。"""
        chosen = self._pick_items("重启哪些服务", [(item["name"], item["id"]) for item in SERVICES])
        if not chosen:
            return
        self._set_status("正在重启服务…")

        def work():
            targets = [item for item in SERVICES if item["id"] in chosen]
            for item in targets:
                if item.get("port"):
                    kill_port(item["port"])
                if item.get("marker"):
                    kill_marker(item["marker"], loose=bool(item.get("marker_loose")))
            time.sleep(1.5)
            for item in targets:
                if item.get("keep") and service_running(item):
                    continue
                if service_running(item):
                    continue
                try:
                    item["start"]()
                except Exception:  # noqa: BLE001
                    _swallowed("except 块")
            return self._collect_states()

        def done(states, error):
            self._refresh_rows(states or {})
            self._set_status("全部服务已重启" if error is None else f"重启失败：{error}")

        self._run_bg(work, done)

    def start_missing(self):
        """只启动没在跑的服务（启动时自动拉起用，不动已经在跑的）。

        顺序走 console_helpers.start_order()：中台/网易云先起，语音/RVC 其次，
        AstrBot/QQ 第三，桌宠、守护最后。守护最后是因为它一起来就会自己拉「缺的」
        服务，先起它会和控制台各拉一份（2026-11-10 实测两份 RVC webui.py）。
        """
        from console_helpers import start_order

        pending = [item for item in start_order() if not service_running(item)]
        if not pending:
            self._set_status("服务都在运行")
            log.info("[启动] 服务都在跑，不用拉起")
            return
        log.info("[启动] 拉起 %d 个服务：%s", len(pending), [item["id"] for item in pending])
        self._start_services(pending)

    def stop_all(self):
        self._set_status("正在关闭全部服务…")

        def work():
            # 先掐中台的守护循环和 watchdog：不然我们刚把中台停掉，它们几秒后又会拉起来，
            # 用户看到的是「全部关闭」关不干净（2026-11-08 实测：中台 3 秒后自动复活、音乐跟着回来）。
            log_action("全部关闭步骤", True, "开始停守护")
            for marker in ("hub_supervisor.ps1", "watchdog.py"):
                try:
                    kill_marker(marker, names=("powershell.exe", "pwsh.exe",
                                               "python.exe", "pythonw.exe"))
                except Exception as error:  # noqa: BLE001 - 停不掉也要继续停其它
                    log.warning("[服务] 停守护失败（%s）：%s", marker, error)
            time.sleep(0.6)
            for port in STOP_PORTS:
                kill_port(port)
            for item in SERVICES:
                if item.get("keep"):
                    continue  # 展示窗口不批量停，避免直播伴侣换窗口
                if item.get("marker"):
                    kill_marker(item["marker"], loose=bool(item.get("marker_loose")))
            # 翻唱中间层的守护被停掉后，它拉起的 app.py 可能还占着 3333：补一刀
            time.sleep(1.5)
            try:
                kill_port(3333)
            except Exception as error:  # noqa: BLE001 - 补刀失败不影响其它
                log.warning("[服务] 补停翻唱中间层失败：%s", error)
            # 采集是独立进程，不在 SERVICES 里，单独走管家停（判断只有一份）
            try:
                import capture_supervisor

                capture_supervisor.stop_all()
            except Exception as error:  # noqa: BLE001 - 停采集失败不影响其它服务
                log.warning("[服务] 停止采集失败：%s", error)
            return self._collect_states()

        def done(states, error):
            self._refresh_rows(states or {})
            self._set_status("已全部关闭" if error is None else f"关闭失败：{error}")
            log_action("全部关闭服务", error is None, str(error or "")[:60])

        self._run_bg(work, done)

    @staticmethod
    def _task_key(current: dict) -> str:
        """当前播放任务的唯一键：优先 queue_item_id，缺了才退回 歌名|ID。

        轮询、/art 请求和封面缓存必须用同一个键；只按歌名会让同一首歌重新排队时
        复用上一任务的封面/歌词（2026-11-16 M4 实测）。
        """
        song_id = str(current.get("song_id") or "")
        song = str(current.get("song") or "")
        return str(current.get("queue_item_id") or (song_id + "|" + song))

    def _snapshot_now(self, snapshot: dict) -> dict:
        """界面状态只认真实播放器和统一暂停状态，不从歌名推断播放。

        当前任务字段必须整份带过来：queue_item_id/platform/media_id 是 /art 的
        身份参数，丢了就会拿网易云 song_id 去查其它平台（2026-11-16 实测）。
        """
        state = snapshot.get("state") or {}
        now_info = snapshot.get("now") or {}
        player = snapshot.get("player") or {}
        current = state.get("current") or {}
        song = str(current.get("song") or "").strip()
        if not song and now_info.get("song") and player.get("playing"):
            song = str(now_info.get("song") or "").strip()
            current = {"song": song, "song_id": now_info.get("id") or "",
                       "source": now_info.get("source") or "",
                       "artist": now_info.get("artist") or "",
                       "platform": now_info.get("platform") or "",
                       "media_id": now_info.get("media_id") or "",
                       "queue_item_id": now_info.get("queue_item_id") or ""}
        paused = bool(state.get("paused") or player.get("paused"))
        result = dict(current)
        result.update({
            "song": song,
            "song_id": str(current.get("song_id") or current.get("id") or ""),
            "artist": str(current.get("artist") or "").strip(),
            "paused": paused,
            "playing": bool(player.get("playing")) and not paused,
            "preparing": state.get("preparing") or {},
            "notice": state.get("notice") or {},
            "offset": float(current.get("lyric_start") or 0),
            "queue_item_id": str(current.get("queue_item_id") or ""),
            "platform": str(current.get("platform") or ""),
            "media_id": str(current.get("media_id") or ""),
        })
        if song and not result["artist"]:
            result["artist"] = "在线播放" if current.get("source") in ("ambient", "stream") else "本机播放"
        return result

    # 音乐
    def _poll_network(self):
        while True:
            # 一次拿全（state + now + player）：分开请求时正好卡在换歌那一瞬间，
            # 界面会看到「一头旧一头新」，甚至歌名闪空（2026-11-08 验收发现）
            snap = None
            try:
                snap = get_json(QUEUE + "/snapshot")
            except Exception:  # noqa: BLE001 - 旧版中台没有这个接口，退回原来的请求
                snap = None
            if not isinstance(snap, dict) or not isinstance(snap.get("state"), dict):
                snap = {"state": get_json(QUEUE + "/state")}
            self._now = self._snapshot_now(snap)
            # 进度、歌单、服务状态都在这条线程里取，界面线程只读缓存
            try:
                self._progress_cache = get_json(QUEUE + "/progress")
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
            try:
                if int(time.time()) % 2 == 0:
                    self._ambient_cache = get_json(QUEUE + "/ambient")
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
            try:
                # 今日花费：平时 20 秒拉一次，界面线程只读缓存；点标题栏余额会置标记，下一拍立即拉
                if self._usage_want_refresh or int(time.time()) % 20 == 0:
                    self._usage_want_refresh = False
                    self._usage_cache = get_json(QUEUE + "/usage/summary?range=today")
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
            try:
                # 服务灯 3 秒一刷：探活里有一个重接口（/health）和一次全进程遍历，
                # 每秒查 10 个服务是控制台 CPU 的主要开销（2026-11-09 实测 13.4%）。
                if time.time() - getattr(self, "_service_stamp", 0.0) >= 3:
                    self._service_stamp = time.time()
                    self._service_cache = [service_running(item) for item in SERVICES]
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
            time.sleep(1)

    def _transport_icon(self, standard):
        """播放控制也走同一套图标，按状态在播放/暂停之间换。"""
        mapping = {
            QStyle.SP_MediaSkipBackward: "step-backward",
            QStyle.SP_MediaSkipForward: "step-forward",
            QStyle.SP_MediaPause: "pause-circle",
            QStyle.SP_MediaPlay: "play-circle",
        }
        return svg_icon(mapping.get(standard, "play-circle"),
                        theme.accent_text(ACCENT, state.RESOLVED), 18)



    def _check_version_stamp(self) -> None:
        """W7：比对 version_stamp.json，包内文件被单独换过就提示（2026-11-11）。"""
        try:
            import hashlib
            import json as _json

            from lib import apppaths

            root = apppaths.app_dir()
            stamp_file = os.path.join(root, "version_stamp.json")
            if not os.path.isfile(stamp_file):
                return
            with open(stamp_file, "r", encoding="utf-8-sig") as handle:
                data = _json.load(handle)
            bad = []
            for rel, digest in (data.get("files") or {}).items():
                path = os.path.join(root, rel)
                if not os.path.isfile(path):
                    bad.append(rel)
                    continue
                with open(path, "rb") as handle:
                    if hashlib.sha1(handle.read()).hexdigest()[:12] != digest:
                        bad.append(rel)
            if bad:
                self._set_status(f"包内文件与版本戳不一致（{len(bad)} 个），建议整包更新")
                log.warning("[版本] 与版本戳不一致：%s", "、".join(bad[:5]))
        except Exception as error:  # noqa: BLE001 - 自检失败不影响使用
            log.warning("[版本] 版本戳自检失败：%s", error)

    def _tick(self):
        if not getattr(self, "_stamp_checked", False):
            self._stamp_checked = True
            self._check_version_stamp()
        self._sync_spend_label()
        self._render_boot_progress()
        states = getattr(self, "_service_cache", None)
        if states and len(states) == len(self.rows):
            for row, running in zip(self.rows, states):
                needs = missing_path(row.item)
                if needs:
                    row.set_blocked(f"未设置「{needs}」：去「设置 → 依赖路径」指一下")
                    continue
                row.button.setEnabled(True)
                row.button.setText("重启")
                row.set_running(running)
        elif not getattr(self, "_service_cache", None):
            for row in self.rows:
                row.set_running(False)
        self._ambient_ticks = getattr(self, "_ambient_ticks", 0) + 1
        if self._ambient_ticks % 2 == 0:
            try:
                self._apply_ambient(getattr(self, "_ambient_cache", {}) or {})
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
        data = self._now
        # 中台提示（直链解析失败/跳过）：同一条只弹一次，别每次刷新都刷屏。
        # 以前失败只写日志，面板一直显示「正在放」，用户以为没点上（2026-11-11）。
        notice = data.get("notice") or {}
        try:
            notice_id = int(notice.get("id") or 0)
        except (TypeError, ValueError):
            notice_id = 0
        if notice_id and notice_id != getattr(self, "_notice_id", 0):
            self._notice_id = notice_id
            notice_text = str(notice.get("text") or "").strip()
            if notice_text:
                self._set_status(notice_text)
        song = data.get("song") or ""
        preparing = str((data.get("preparing") or {}).get("song") or "").strip()
        if preparing and getattr(self, "_pending", 0) == 0:
            self._set_status(f"正在准备翻唱《{preparing}》…当前歌继续放")
        playing = bool(data.get("playing")) and not data.get("paused")
        if hasattr(self, "transport_buttons"):
            icon = QStyle.SP_MediaPause if (song and playing) else QStyle.SP_MediaPlay
            self.transport_buttons["play"].setIcon(self._transport_icon(icon))
            self.transport_buttons["play"].setToolTip("暂停" if (song and playing) else "播放")
        if song:
            self.meta.setVisible(True)
            self.song.setText(f"《{song}》")
            play_state = "已暂停" if data.get("paused") else (
                "播放中" if data.get("playing") else "")
            self.meta.setText(" · ".join(x for x in (data.get("artist"), play_state) if x))
        else:
            self.song.setText("没有在放歌")
            # 不隐藏这一行：隐藏会让下面的歌词和按钮整体上移 28 像素。留空占位即可。
            self.meta.setVisible(True)
            self.meta.setText("")
            self.lyric.setHtml(
                f'<p align="center" style="color:{state.tokens()["faint"]};">'
                "点歌后这里显示歌词</p>")
            self._style_empty_player()
            self._lyrics = []
            self._trans = []
            self.cover.setPixmap(QPixmap())
            self.cover.setText("♪")
            self._cover_source = None
            self._art_task = ""
            self._lyric_song = ""
            self._cover_key = ""
            self._cover_task = ""
            self._cover_image = None
            self._cover_image_task = ""
            self._cover_try = 0.0
        task_key = self._task_key(data)
        if song and task_key != self._lyric_song:
            self._lyric_song = task_key
            self._art_task = task_key
            self._lyric_start = time.time()
            self._lyrics = []
            self._trans = []
            self.lyric.setHtml("")
            self.lyric.setStyleSheet("")
            # 换歌**不清**旧封面：新封面没到之前先留着上一张，否则切歌会闪成空白。
            # 洛雪音乐也是封面/歌词和音频并行取，图片到达才替换（2026-11-10 用户反馈封面消失）。
            # 但缓存和重试按任务键认：旧任务的图不算当前任务已经取到。
            self._cover_key = task_key
            cached = (getattr(self, "_cover_cache", None) or {}).get(task_key)
            if cached is not None and not cached.isNull():
                self._cover_source = cached
                self._cover_image = None
                self._cover_image_task = ""
                self._cover_task = task_key
                self._apply_cover_now()
            self._cover_try = time.time()
            threading.Thread(target=self._fetch_art,
                             args=(song, data.get("artist") or "", data.get("song_id") or "",
                                   data.get("platform") or "", data.get("queue_item_id") or "",
                                   data.get("media_id") or ""),
                             daemon=True).start()
        # 封面没取到就隔一会儿再试：歌曲刚起播时网易云经常还没返回封面。
        # 判断的是「当前任务有没有自己的封面」，不是「界面上有没有图」——切歌后
        # 旧封面还留着，不能因此把新任务的取图重试挡掉（2026-11-16 实测）。
        if song and getattr(self, "_cover_task", "") != task_key:
            last = float(getattr(self, "_cover_try", 0) or 0)
            if time.time() - last > 10:
                self._cover_try = time.time()
                threading.Thread(target=self._fetch_art,
                                 args=(song, data.get("artist") or "", data.get("song_id") or "",
                                       data.get("platform") or "", data.get("queue_item_id") or "",
                                       data.get("media_id") or ""),
                                 daemon=True).start()
        try:
            prog = getattr(self, "_progress_cache", {}) or {}
            duration = float(prog.get("duration") or 0)
            elapsed = float(prog.get("elapsed") or 0)
            self._elapsed = elapsed
            if song and duration > 1:
                self.progress.setVisible(True)
                self.progress.setValue(int(max(0.0, min(1.0, elapsed / duration)) * 1000))
            else:
                self.progress.setVisible(False)
                self.progress.setValue(0)
        except Exception:  # noqa: BLE001
            self.progress.setVisible(False)
        self._tick_lyric()

    def _art_task_is_current(self, task_key: str) -> bool:
        """回包必须仍属于当前任务；没有任务键的旧装配才放行。"""
        if not hasattr(self, "_art_task"):
            return True
        return str(getattr(self, "_art_task", "") or "") == str(task_key or "")

    def _fetch_art(self, song, artist, song_id="", platform="", queue_item_id="", media_id=""):
        """取当前任务的封面/歌词；迟到或过期回包一个字都不写。

        /art 的 ``id`` 对网易云是 song_id，对其它平台是 media_id：不能把网易云
        song_id 拿去查酷我/QQ，否则会拿到另一首歌的图（2026-11-16 实测）。
        """
        song_id = str(song_id or "")
        media_id = str(media_id or "")
        platform = str(platform or "")
        queue_item_id = str(queue_item_id or "")
        task_key = queue_item_id or (song_id + "|" + str(song or ""))
        if not self._art_task_is_current(task_key):
            return
        query = song
        if not song_id and not media_id and artist and artist not in ("本机播放", "在线播放"):
            query = f"{song} {artist}".strip()
        exact = bool((platform and platform != "netease" and media_id)
                     or ((not platform or platform == "netease") and (song_id or media_id)))

        def params_for(current_query: str) -> dict:
            params = {"queue_item_id": queue_item_id}
            if platform and platform != "netease":
                params.update({"q": song, "platform": platform, "artist": artist or ""})
                if media_id:
                    # 跨平台分支里 /art 的 id 就是 media_id，绝不回退成 song_id。
                    params["id"] = media_id
                    params["media_id"] = media_id
            elif song_id or media_id:
                params["id"] = song_id or media_id
                if media_id:
                    params["media_id"] = media_id
            else:
                params["q"] = current_query
            return params

        art = {}
        for _attempt in range(3):
            try:
                payload = get_json(f"{MEDIA}/art?" + urllib.parse.urlencode(params_for(query)))
            except Exception:  # noqa: BLE001
                payload = {}
            art = payload if isinstance(payload, dict) else {}
            if art.get("stale"):
                return
            response_task = str(art.get("queue_item_id") or "")
            if response_task and response_task != task_key:
                return
            if not self._art_task_is_current(task_key):
                return
            if art and (art.get("cover") or art.get("lines")):
                break
            time.sleep(1.2)
        lines = art.get("lines") or []
        # 精确版本没歌词就到此为止；只有「压根没有 ID、按歌名+歌手查」时才允许
        # 退回更宽的只按歌名搜索，否则会把别的版本歌词贴到当前任务上。
        if not lines and query != song and not exact:
            try:
                payload = get_json(f"{MEDIA}/art?" + urllib.parse.urlencode(
                    {"q": song, "queue_item_id": queue_item_id}))
            except Exception:  # noqa: BLE001
                payload = {}
            fallback = payload if isinstance(payload, dict) else {}
            if fallback.get("stale"):
                return
            response_task = str(fallback.get("queue_item_id") or "")
            if response_task and response_task != task_key:
                return
            if not self._art_task_is_current(task_key):
                return
            art = fallback
            lines = art.get("lines") or []
        if not self._art_task_is_current(task_key):
            return
        self._lyrics = lines
        self._trans = art.get("trans") or []
        self._lyric_start = time.time()
        cover = str(art.get("cover") or "")
        if cover and os.path.isfile(cover):
            image = QImage(cover)
            if not image.isNull() and self._art_task_is_current(task_key):
                self._cover_image = image
                self._cover_image_task = task_key
                self._cover_serial = getattr(self, "_cover_serial", 0) + 1
                self._cover_arrived.emit()



    @staticmethod
    def _line_of(item):
        """歌词行有两种形状：{"text","time"} 或 ["text", start]；统一取出来。"""
        if isinstance(item, dict):
            return str(item.get("text") or ""), float(item.get("time") or item.get("start") or 0)
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            first, second = item[0], item[1]
            # 两种顺序都见过：[文本, 时间] 和 [时间, 文本]；谁像数字谁就是时间，
            # 之前只按前者解，把 205.0 这种时间戳当歌词显示了
            try:
                start = float(first)
                return str(second or ""), start
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
            try:
                start = float(second)
                return str(first or ""), start
            except Exception:  # noqa: BLE001
                return str(first or ""), 0.0
        return "", 0.0




    def eventFilter(self, obj, event):
        """封面：左右拖 = 上一首/下一首，单击 = 播放/暂停，状态图标淡出。"""
        if obj is getattr(self, "cover", None):
            kind = event.type()
            if kind == QEvent.Enter:
                self._set_status("封面：左右拖动切歌，单击播放/暂停，双击开悬浮播放器")
            elif kind == QEvent.Leave:
                self._status_at = 0        # 让下一次轮询把状态栏刷回歌单信息
            elif kind == QEvent.MouseButtonPress and event.button() == Qt.LeftButton:
                self._cover_press = event.position().toPoint()
            elif kind == QEvent.MouseButtonDblClick:
                # 双击 = 开/关悬浮播放器。Qt 的双击序列是「按下、松开、双击」，
                # 中间那次松开会被当成单击，所以单击暂停必须延后一点点再执行，
                # 双击时把这一次撤掉，否则「双击开悬浮窗」会顺手把歌暂停了。
                self._cover_press = None
                timer = getattr(self, "_cover_click_timer", None)
                if timer is not None:
                    timer.stop()
                self.toggle_player_float()
                return True
            elif kind == QEvent.MouseButtonRelease and self._cover_press is not None:
                dx = event.position().toPoint().x() - self._cover_press.x()
                self._cover_press = None
                if abs(dx) >= 50:
                    if dx < 0:
                        self.next_song()
                    else:
                        self.prev_song()
                    self._flash_cover_state("⏭" if dx < 0 else "⏮")
                elif abs(dx) < 8:
                    if getattr(self, "_cover_click_timer", None) is None:
                        self._cover_click_timer = QTimer(self)
                        self._cover_click_timer.setSingleShot(True)
                        self._cover_click_timer.timeout.connect(self._cover_click_pause)
                    self._cover_click_timer.start(min(400, QApplication.doubleClickInterval()))
        return super().eventFilter(obj, event)












    def _on_bg_ready(self, cb, result, error) -> None:
        """后台结果回到主线程再执行回调；槽在本窗口对象上，Qt 会自动排队到 GUI 线程。"""
        try:
            cb(result, error)
        except Exception:  # noqa: BLE001
            _swallowed("except 块")

    def _run_bg(self, fn, on_done=None) -> None:
        """把会等端口的操作扔到后台线程，界面立刻返回，绝不卡住。"""
        self._pending = getattr(self, "_pending", 0) + 1
        spinner = getattr(self, "spinner", None)
        if spinner is not None:
            spinner.start()

        def finish(result, error):
            self._pending = max(0, getattr(self, "_pending", 1) - 1)
            if getattr(self, "_pending", 0) == 0 and spinner is not None:
                spinner.stop()
            if on_done is not None:
                on_done(result, error)

        def work():
            result, error = None, None
            try:
                result = fn()
            except Exception as exc:  # noqa: BLE001
                error = exc
            self._bg_ready.emit(finish, result, error)

        threading.Thread(target=work, daemon=True).start()

    # 麦克风




    # 回复方式

    # 对话记录




    @staticmethod
    def _pid_alive(pid: int) -> bool:
        """判断进程还在不在。

        不能用 os.kill(pid, 0)：Windows 上除了 CTRL_C/CTRL_BREAK 以外，
        任何信号都会被当成 TerminateProcess，等于直接把悬浮窗杀了。
        """
        if pid <= 0:
            return False
        if os.name == "nt":
            import ctypes
            handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, int(pid))
            if not handle:
                return False
            try:
                code = ctypes.c_ulong()
                if not ctypes.windll.kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                ctypes.windll.kernel32.CloseHandle(handle)
        try:
            os.kill(pid, 0)
            return True
        except OSError:
            return False













    def _restore_chat(self, channel: str) -> None:
        """把某一栏从悬浮状态收回控制台（顺便记住它的位置和大小）。

        窗口对象留着不销毁：再次「悬浮」直接 show，省掉重新读日志、建控件的几百毫秒。
        """
        self._save_chat_geo(channel, self._chat_windows.get(channel))
        self.float_btns[channel].setText("悬浮")
        self._remember_float(self._chat_float_key(channel), False)


    # 付费

    def _app_icon(self):
        """用大肥鱼自己的图标：窗口、任务栏、托盘共用一张。"""
        from PySide6.QtGui import QIcon
        path = os.path.join(apppaths.res_dir(), "assets", "icon.png")
        if os.path.isfile(path):
            icon = QIcon(path)
            log.info("窗口/托盘图标取自 %s，是否为空=%s", path, icon.isNull())
            return icon
        log.warning("没找到 icon.png，退回系统图标：%s", path)
        return self.style().standardIcon(QStyle.SP_ComputerIcon)

    # ---- 直播设置：按平台存取 ----








    def _on_mic_reply_all(self, on: bool) -> None:
        set_mic_reply_all(bool(on))
        self._confirm_state("全部回复", load_mic_reply_all, bool(on))






    def closeEvent(self, event):
        """点右上角叉不退出，只收进托盘；退出要用托盘菜单。"""
        event.ignore()
        self.hide()

    def _asr_service_choices(self, vendor: str | None = None, mode: str = "",
                             authorization: dict | None = None) -> list:
        """按当前厂商和模式列出服务；跟随 AstrBot 时直接列出其提供商。"""
        from console_settings import service_choice_title
        from lib import asr_matrix, llm_pick
        from lib import settings as _st

        vendor = str(_st.get("voice.asr_vendor") if vendor is None else vendor or "")
        if not vendor:
            return llm_pick.startup_choices("asr")
        mode = str(mode or _st.get("voice.asr_mode") or "stream")
        authorization = authorization if isinstance(authorization, dict) else {}
        current = ""
        try:
            import json as _json
            import os as _os

            path = _os.path.join(_os.environ.get("PYMSS_DATA_DIR")
                                 or _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "data"),
                                 "asr_last.json")
            with open(path, encoding="utf-8") as _fh:
                route = _json.load(_fh) or {}
            if route.get("vendor") == vendor:
                # 只取最后的引擎名：「实时语音识别 · 通用引擎」→「通用引擎」
                current = asr_matrix.label(str(route.get("service") or "")).split(" · ")[-1]
        except Exception:  # noqa: BLE001 - 拿不到就不显示当前
            current = ""
        auto_text = "自动（按优先级）" + (f" · 当前 {current}" if current else "")
        items = [("auto", auto_text)]
        for item in asr_matrix.services(vendor, mode):
            items.append((item["key"], service_choice_title(
                item, False, authorization.get(item["key"]))))
        return items

    def _desktop_service_choices(self, vendor: str = "",
                                 authorization: dict | None = None) -> list:
        """电脑声音的识别服务：固定流式，只列该厂商的流式服务。"""
        from console_settings import service_choice_title
        from lib import asr_matrix
        from lib import settings as _st

        vendor = str(vendor or _st.get("desktop.asr_vendor") or "doubao")
        authorization = authorization if isinstance(authorization, dict) else {}
        items = [("auto", "自动（按优先级）")]
        for item in asr_matrix.services(vendor, "stream"):
            items.append((item["key"], service_choice_title(
                item, True, authorization.get(item["key"]))))
        return items

    def _asr_route_note(self, which: str) -> str:
        """运行状态里的识别说明：现在用什么、优先级是什么（统一这个格式）。"""
        import json as _json
        import os as _os

        from lib import asr_matrix
        from lib import settings as _st

        def current_engine(vendor: str) -> str:
            try:
                path = _os.path.join(
                    _os.environ.get("PYMSS_DATA_DIR")
                    or _os.path.join(_os.path.dirname(_os.path.abspath(__file__)), "data"),
                    "asr_last.json")
                with open(path, encoding="utf-8") as handle:
                    route = _json.load(handle) or {}
                if route.get("vendor") == vendor and route.get("service"):
                    return asr_matrix.label(str(route["service"])).split(" · ")[-1]
            except Exception:  # noqa: BLE001 - 没记录就不显示当前
                _swallowed("except 块")
            return ""

        if which == "mic":
            vendor = str(_st.get("voice.asr_vendor") or "")
            if not vendor:
                from lib import llm_pick

                service = str(_st.get("voice.asr_service") or "")
                conn = llm_pick.stt_conn("" if service == "auto" else service)
                label = str(conn.get("model") or conn.get("id") or "未配置")
                return f"现在：跟随 AstrBot · {label}"
            mode = str(_st.get("voice.asr_mode") or "stream")
            service = str(_st.get("voice.asr_service") or "auto")
            now = asr_matrix.summary(mode, vendor, service)
            engine = current_engine(vendor)
            if engine:
                now += f" · 当前 {engine}"
            chain = [asr_matrix.label(key).split(" · ")[-1]
                     for key in asr_matrix.chain(vendor, mode, service)]
            return f"现在：{now}\n优先级：{' → '.join(chain)}"

        vendor = str(_st.get("desktop.asr_vendor") or "doubao")
        service = str(_st.get("desktop.asr_service") or "auto")
        chain = asr_matrix.chain(vendor, "stream", service)
        selected = asr_matrix.capability(service)
        picked = (service if service not in ("", "auto")
                  and selected["wired"] and selected["vendor"] == vendor
                  and selected["mode"] == "stream" else "")
        if not picked:
            picked = next((key for key in asr_matrix.chain(vendor, "stream", "auto")
                           if asr_matrix.capability(key)["wired"]), "")
        cap = asr_matrix.capability(picked) if picked else {}
        now = asr_matrix.summary("stream", vendor, service)
        if picked and service in ("", "auto"):
            now += f" · 当前 {asr_matrix.label(picked).split(' · ')[-1]}"
        if cap and not cap["wired"]:
            now += " · 未接入"
        if cap.get("endpoint"):
            endpoint = str(cap["endpoint"])
            if cap.get("endpoint_default_ms") is not None:
                endpoint += f" · 默认 {cap['endpoint_default_ms']} 毫秒"
        elif cap:
            endpoint = "由服务端自动断句"
        else:
            endpoint = "没有可用的已接入服务"
        return (f"现在：{now}\n断句：{endpoint}"
                f"\n优先级：{' → '.join(asr_matrix.label(key).split(' · ')[-1] for key in chain)}")

    def open_settings_dialog(self) -> None:
        from console_settings import SettingsDialog
        from console_shell import dialog_qss

        dialog = SettingsDialog(self)
        self._settings_dialog = dialog
        self._settings_qss = dialog_qss
        try:
            dialog.exec()
        finally:
            self._settings_dialog = None
            dialog.deleteLater()

    def open_theme_dialog(self):
        try:
            from lib import float_style
            float_bg = float_style.read()
        except Exception:  # noqa: BLE001
            float_bg = "card"
        dialog = ThemeDialog(self, ACCENT, CARD_ALPHA, CHAT_FONT, COVER_MODE, float_bg,
                             follow_cover=bool(getattr(self, "_follow_cover", False)),
                             appearance=APPEARANCE)
        try:
            accepted = dialog.exec() == QDialog.Accepted
            result = dialog.result
        finally:
            dialog.deleteLater()
        if accepted and result:
            self.apply_theme(result)

    def _open_hub_window(self) -> None:
        """把「直播中台8897」那个**原来的服务窗口**弄回来：有就还原，没有就重启中台并开窗。

        为什么不能只 tail 日志：用户要的是原来那个中台窗口（里面是 hub 自己的输出），
        另开一个 PowerShell 读 runtime.log 既不是同一个窗口，GBK 控制台读 UTF-8 还会乱码。

        为什么窗口会丢：中台热重启时守护故意只杀进程、不开新窗（防重复标签页）。
        所以拿回窗口只能按同样方式重开：停掉 hub + supervisor，再用 hub_supervisor.ps1 起一个。
        代价是中台重启几秒（抖音采集是独立进程，不受影响）。
        """
        try:
            import ctypes
            import socket
            from ctypes import wintypes

            user32 = ctypes.windll.user32

            def _find(part: str) -> list:
                found = []

                @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
                def callback(hwnd, _lparam):
                    length = user32.GetWindowTextLengthW(hwnd)
                    if length:
                        buffer = ctypes.create_unicode_buffer(length + 1)
                        user32.GetWindowTextW(hwnd, buffer, length + 1)
                        if part in buffer.value:
                            found.append(hwnd)
                    return True

                user32.EnumWindows(callback, 0)
                return found

            existing = _find("直播中台")
            if existing:
                user32.ShowWindow(existing[0], 9)      # SW_RESTORE：最小化的还原出来
                user32.SetForegroundWindow(existing[0])
                self.status.setText("直播中台窗口已还原")
                return

            # 没有窗口：停掉 hub 和它的 supervisor 循环，再按守护同款命令开一个
            import psutil

            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                cmdline = " ".join(proc.info.get("cmdline") or [])
                if "hub_supervisor.ps1" in cmdline or (
                        "hub.py" in cmdline and "python" in (proc.info.get("name") or "")):
                    try:
                        proc.kill()
                    except Exception as error:  # noqa: BLE001 - 进程可能刚好自己退了
                        log.debug("[设置] 结束中台进程失败（可能已退出）：%s", error)
            deadline = time.time() + 10.0
            while time.time() < deadline:
                with socket.socket() as sock:
                    sock.settimeout(0.3)
                    if sock.connect_ex(("127.0.0.1", 8897)) != 0:
                        break
                time.sleep(0.3)
            inner = (f"title 直播中台8897 && cd /d {HERE} && "
                     "powershell -NoProfile -ExecutionPolicy Bypass "
                     f"-File {os.path.join(HERE, 'hub_supervisor.ps1')} & exit /b 0")
            subprocess.Popen(["wt.exe", "-w", "-1", "new-tab", "--title", "直播中台8897",
                              "cmd", "/c", inner],
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            self.status.setText("正在重启中台并打开服务窗口…")
        except Exception as error:  # noqa: BLE001 - 开不出来要说原因，不能静默
            log.warning("[设置] 打开中台服务窗口失败：%s", error)
            try:
                self.status.setText(f"打不开中台窗口：{str(error)[:40]}")
            except Exception:  # noqa: BLE001, S110 - 状态栏都没了就算了
                pass

    def _apply_cover_theme(self, image) -> None:
        """开了「跟随封面换色」就按封面主色换主题色。

        只换强调色，模式/字号/背景图/悬浮窗原样带过去（apply_theme 用当前值兜底，
        不会因为没传某个键就把它清空）。
        """
        if not getattr(self, "_follow_cover", False):
            return
        try:
            from lib import cover_color

            color = cover_color.accent_for_image(image)
            name = color
        except Exception as error:  # noqa: BLE001 - 取色失败就维持当前主题
            log.warning("[主题] 封面取色失败：%s", error)
            return
        if not color or str(color).lower() == str(ACCENT).lower():
            return
        self.apply_theme({"accent": color})
        log.info("[主题] 跟随封面换成 %s（%s）", name, color)

    def _repaint_accent(self) -> None:
        """换色后把已经建好的控件重画一遍。

        自绘控件（服务灯、开关、标题栏）是在 paint 时才读 state.ACCENT，所以 update()
        就够；服务灯还要按当前状态重设一次颜色。以前换主题只重设了窗口样式表，
        已经画出来的灯/按钮要等下一次状态刷新才变色（2026-11-10 用户反馈）。
        """
        # 设置对话框开着的时候也要换色：ThemeAwareDialog 自己重刷，不重建窗口
        dialog = getattr(self, "_settings_dialog", None)
        if dialog is not None:
            try:
                restyle = getattr(dialog, "restyle", None)
                if callable(restyle):
                    restyle()
                else:
                    dialog.setStyleSheet(self._settings_qss())
                    dialog.update()
            except Exception as error:  # noqa: BLE001 - 重刷失败不影响主窗换色
                log.warning("[主题] 重刷设置对话框失败：%s", error)
        try:
            for row in getattr(self, "rows", []):
                row.set_running(bool(getattr(row, "running", False)))
        except Exception as error:  # noqa: BLE001 - 重设失败不影响换色本身
            log.warning("[主题] 重画服务行失败：%s", error)
        # 统一走 lib.qt_repaint：QListView 这类 item view 的 update() 不接受无参调用，
        # 以前直接 widget.update() 会抛 TypeError，把 apply_theme 后半段（含存盘）打断
        try:
            from lib import qt_repaint

            qt_repaint.repaint_all(self.findChildren(QWidget))
        except Exception as error:  # noqa: BLE001 - 重画失败不影响换色本身
            log.warning("[主题] 批量重画失败：%s", error)
        self.update()

    def _repr_theme_data(self) -> dict:
        """当前实际生效的主题（含 appearance 与文件里的未知键）。"""
        data = dict(getattr(state, "THEME", {}) or {})
        data.update({
            "accent": ACCENT,
            "appearance": APPEARANCE,
            "bg_image": BG_IMAGE,
            "cover_mode": COVER_MODE,
            "card_alpha": CARD_ALPHA,
            "chat_font": CHAT_FONT,
            "follow_cover": bool(getattr(self, "_follow_cover", False)),
        })
        return data

    def _watch_theme_file(self) -> None:
        """主题文件被别处改了就自己跟上（跟随封面换色、另一个窗口写主题）。

        2026-11-17：以前只比 accent，换外观模式 / 字体 / 背景图不会跟上；
        现在比 lib.theme.signature()，模式、字体、背景任一变化都整体重应用。
        """
        try:
            signature = theme.signature()
        except Exception:  # noqa: BLE001 - 读不到主题就什么都不做
            return
        if signature == getattr(self, "_theme_signature", None):
            return
        try:
            data = dict(theme.values())
        except Exception:  # noqa: BLE001 - 文件坏了就保持现状
            return
        self.apply_theme(data)

    def _refresh_titlebar_icons(self) -> None:
        """标题栏图标跟着主题重刷：暗色下不能还是深色图标。

        TitleBar 自己有一套按令牌定时重染的实现；这里只是换主题时立即触发一次，
        不重复画第二套颜色。
        """
        bar = getattr(self, "titlebar", None)
        if bar is not None:
            apply_icons = getattr(bar, "_apply_theme_icons", None)
            try:
                if callable(apply_icons):
                    apply_icons()
            except Exception as error:  # noqa: BLE001 - 图标换色失败不影响主题本身
                log.warning("[主题] 重刷标题栏图标失败：%s", error)
        if hasattr(self, "live_platform_btn"):
            try:
                color = str(state.tokens()["text"])
                if str(getattr(self, "_live_platform", "")).lower() == "bilibili":
                    self.live_platform_btn.setIcon(bilibili_icon(color, 16))
                else:
                    self.live_platform_btn.setIcon(douyin_icon(color, 16))
            except Exception as error:  # noqa: BLE001
                log.warning("[主题] 重刷平台图标失败：%s", error)

    def apply_theme(self, data: dict) -> None:
        """应用主题：外观模式、颜色、白底透明度、背景图、封面样式、字号。"""
        global ACCENT, APPEARANCE, RESOLVED, BG_IMAGE, COVER_MODE, CARD_ALPHA, CHAT_FONT, STYLE
        incoming = dict(data or {})
        ACCENT = str(incoming.get("accent") or ACCENT)
        APPEARANCE = str(incoming.get("appearance") or APPEARANCE)
        if APPEARANCE not in theme.APPEARANCES:
            APPEARANCE = "light"
        RESOLVED = theme.resolve(APPEARANCE)
        if "bg_image" in incoming:
            BG_IMAGE = str(incoming.get("bg_image") or "")
        COVER_MODE = str(incoming.get("cover_mode") or COVER_MODE)
        if incoming.get("card_alpha") is not None:
            CARD_ALPHA = int(incoming["card_alpha"])
        if incoming.get("chat_font") is not None:
            CHAT_FONT = float(incoming["chat_font"])
        if "follow_cover" in incoming:
            self._follow_cover = bool(incoming["follow_cover"])
        # 合并到共享状态：未知键和 appearance 都不丢
        state.THEME = dict(getattr(state, "THEME", {}) or {})
        state.THEME.update(incoming)
        state.apply(accent=ACCENT, card_alpha=CARD_ALPHA, chat_font=CHAT_FONT,
                    cover_mode=COVER_MODE, bg_image=BG_IMAGE,
                    appearance=APPEARANCE, resolved=RESOLVED,
                    **{key: value for key, value in incoming.items()
                       if key not in ("accent", "card_alpha", "chat_font", "cover_mode",
                                      "bg_image", "appearance")})
        STYLE = style_qss(theme.palette(RESOLVED, ACCENT, CARD_ALPHA),
                          accent=ACCENT, card_alpha=CARD_ALPHA, font=theme.font_name())
        self.setStyleSheet(STYLE)
        palette = self.palette()
        palette.setColor(QPalette.Window, QColor(state.tokens()["window"]))
        self.setPalette(palette)
        # 注意：重画/广播放在函数最后（存盘之后）。以前放在这里，item view 的 update()
        # 一抛异常就把后面 save_theme() 跳过了，主题文件停在旧色（2026-11-10 实机）。
        self._bg_pixmap = QPixmap(BG_IMAGE) if BG_IMAGE and os.path.isfile(BG_IMAGE) else None
        state.save_theme(self._repr_theme_data())
        # 悬浮窗背景：两个悬浮窗都读这一份文件，写进去它们自己 1 秒内换肤
        if incoming.get("float_bg"):
            try:
                from lib import float_style
                float_style.write(str(incoming["float_bg"]))
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
        # 背景透明度：同一个 float_style.json 的 opacity，两个悬浮窗一起跟
        if incoming.get("float_opacity") is not None:
            try:
                from lib import float_style
                float_style.write_opacity(int(incoming["float_opacity"]))
            except Exception:  # noqa: BLE001
                _swallowed("except 块")
        if hasattr(self, "_accent_dots_widgets"):
            self._accent_dots(ACCENT)
        if hasattr(self, "ambient_toggle"):
            self._style_ambient(self.ambient_toggle.isChecked())
        if hasattr(self, "cover_buttons"):
            self._sync_cover_buttons()
        self._refresh_titlebar_icons()
        try:
            app = QApplication.instance()
            if app is not None:
                app.setStyleSheet(app_chrome_qss())
        except Exception:  # noqa: BLE001 - 应用级兜底失败不影响窗口主题
            _swallowed("except 块")
        if not (getattr(self, "_now", {}) or {}).get("song"):
            try:
                self._style_empty_player()
            except Exception:  # noqa: BLE001 - 空播放器还没建好就跳过
                _swallowed("except 块")
        # 封面样式变了必须立刻重画一次：圆形模式有 33ms 旋转定时器在刷新，
        # 方形模式那支定时器直接返回，不重画的话画面会一直停在上一帧的圆图，
        # 看起来就像「切不回方形、卡住了」。
        try:
            source = getattr(self, "_cover_source", None)
            if source is not None and not source.isNull() and hasattr(self, "cover"):
                self.cover.setPixmap(self._rounded_cover(source))
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        # 进度条是自己带样式表的控件，不会跟全局 QSS 走，换主题必须单独重刷一次。
        # 之前只在 _apply_accent（动画那条路）里刷，而主题对话框走的是 apply_theme，
        # 所以换完色进度条还是老的。
        if hasattr(self, "progress"):
            self.progress.setStyleSheet(self._progress_style(ACCENT))
        # 上一首 / 播放暂停 / 下一首 三个图标都按主题色重刷
        if getattr(self, "transport_buttons", None):
            playing = bool(self._now.get("playing")) and not self._now.get("paused")
            has_song = bool(self._now.get("song"))
            icons = {
                "prev": QStyle.SP_MediaSkipBackward,
                "play": QStyle.SP_MediaPause if (has_song and playing) else QStyle.SP_MediaPlay,
                "next": QStyle.SP_MediaSkipForward,
            }
            for key, standard in icons.items():
                button = self.transport_buttons.get(key)
                if button is not None:
                    button.setIcon(self._transport_icon(standard))
        # 最后才重画：存盘、悬浮窗样式、进度条、图标都已完成，重画失败也不影响落盘
        try:
            self._repaint_accent()
        except Exception as error:  # noqa: BLE001 - 重画失败不影响已经生效的换色
            log.warning("[主题] 重画失败：%s", error)
        self.update()
        self._theme_signature = theme.signature()
        # 广播一次「主题变了」：控制台、播放器悬浮、对话悬浮在同一刻换色，
        # 不再各自等 40ms/400ms/1s 的轮询（2026-11-10 用户要求「同时」）。
        try:
            from lib import theme_bus

            theme_bus.broadcast()
        except Exception as error:  # noqa: BLE001 - 广播失败时各窗口还有轮询兜底
            log.warning("[主题] 广播失败：%s", error)

    def _clamp_pos(self, x: int, y: int):
        """把窗口夹回可见屏幕，换过显示器也不会跑到屏幕外。"""
        from PySide6.QtGui import QGuiApplication as _QGui
        for screen in _QGui.screens():
            geo = screen.availableGeometry()
            if geo.contains(x + 40, y + 40):
                return x, y
        geo = _QGui.primaryScreen().availableGeometry()
        x = max(geo.left(), min(x, geo.right() - self.width()))
        y = max(geo.top(), min(y, geo.bottom() - self.height()))
        return x, y


    def moveEvent(self, event):
        super().moveEvent(event)
        if self.isVisible():
            self._save_pos()

    def hideEvent(self, event):
        self._save_pos()
        super().hideEvent(event)


    #: 开程序时要确认在跑的核心服务端口；缺哪个就拉起整套启动脚本（它只补没起的）
    CORE_PORTS = (8897, 9880, 7897, 3003, 3333, 6186)

    def after_services_ready(self) -> None:
        """等播放链路（8897 中台 + 3003 网易云）通了再做启动动作。

        以前是固定延时 2.5 秒 / 3.5 秒：机器慢的时候服务还没起就抢跑，
        机器快的时候白等。现在改成每秒探一次端口，就绪立刻做，最多等 90 秒。
        """
        from lib import service_priority

        state = {"tries": 0}

        def tick() -> None:
            from lib import service_health

            state["tries"] += 1
            ready = service_priority.ready(
                lambda port: service_health.port_alive(port, timeout=0.3))
            if not ready and state["tries"] <= 90:
                return
            timer.stop()
            if not ready:
                log.warning("[启动] 90 秒没等到播放链路，仍按现状推麦克风/采集")
            self.sync_mic_state()
            self.start_captures_on_boot()
            log.info("[启动] 服务就绪（第 %d 秒），麦克风与采集已跟进", state["tries"])

        timer = QTimer(self)
        timer.timeout.connect(tick)
        timer.start(1000)
        tick()

    def start_captures_on_boot(self) -> None:
        """开程序时按当前直播模式把采集进程拉起来（模式以中台 /live/source 为准）。"""
        def work() -> None:
            mode = ""
            try:
                info = get_json(QUEUE + "/live/source") or {}
                mode = str(info.get("mode") or "")
            except Exception as error:  # noqa: BLE001 - 读不到模式就按「都该采」处理
                log.warning("[采集] 读直播模式失败：%s", str(error)[:60])
            try:
                import capture_supervisor

                started = capture_supervisor.start_for_mode(mode or None)
                if started:
                    log.info("[采集] 按模式 %s 启动：%s", mode or "全部", started)
                else:
                    # 空列表有两种意思：本来就在跑，或者当前配置下压根不该跑（没填房间号）。
                    # 以前一律写成「都已在跑」，新装没配房间号时日志会骗人（2026-11-13 部署实测）。
                    state = capture_supervisor.state()
                    wanted = [k for k, v in state.items()
                              if v.get("want") and (not mode or mode in (k, "both"))]
                    idle = [k for k in wanted if not state[k].get("alive")]
                    if idle:
                        log.warning("[采集] %s 没有启动：房间号没填或启动失败"
                                    "（/live/source 的 douyin_on 会是 false）", "、".join(idle))
                    elif wanted:
                        log.info("[采集] 模式 %s 对应的采集都已在跑", mode or "全部")
                    else:
                        log.warning("[采集] 没填房间号，采集不会启动：先到「设置 → 状态信息」填房间号")
            except Exception as error:  # noqa: BLE001 - 拉不起来只记日志，不影响界面
                log.warning("[采集] 启动失败：%s", str(error)[:80])

        threading.Thread(target=work, daemon=True).start()

    def ensure_services_started(self) -> None:
        """开控制台时把没启动的服务拉起来，已经在跑的不碰。

        只关控制台、服务还热跑时，下次开程序要能自动补上关掉的那几个。
        """
        try:
            from lib import service_health

            missing = [port for port in self.CORE_PORTS
                       if not service_health.port_alive(port, timeout=0.3)]
        except Exception as error:  # noqa: BLE001 - 探测失败就当全部缺失
            log.warning("[启动] 端口探测失败：%s", error)
            missing = list(self.CORE_PORTS)
        if not missing:
            log.info("[启动] 服务都在跑，不用拉起")
            return
        log.info("[启动] 有 %d 个端口没起，拉起缺失的服务：%s", len(missing), missing)

        def work() -> None:
            try:
                import subprocess

                from console_state import STARTUP_TARGET

                if not os.path.isfile(STARTUP_TARGET):
                    log.warning("[启动] 找不到启动脚本：%s", STARTUP_TARGET)
                    return
                subprocess.Popen(
                    [sys.executable, "-X", "utf8", STARTUP_TARGET],
                    cwd=os.path.dirname(STARTUP_TARGET),
                    creationflags=0x00000008,
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    stdin=subprocess.DEVNULL)
            except Exception as error:  # noqa: BLE001 - 拉不起来只记日志
                log.warning("[启动] 拉起服务失败：%s", error)

        threading.Thread(target=work, daemon=True).start()

    def _quit_app(self) -> None:
        """托盘退出：先把「到点强退」挂上，再收托盘、退事件循环。

        为什么先挂强退：以前用 QTimer.singleShot(400, os._exit) 兜底，可一旦
        app.quit() 让事件循环先结束，这个定时器就永远不会触发；只要有非 daemon
        线程没退，进程就一直挂着，表现为「点了退出，窗口没了但程序还在」。
        用独立线程定时，和 Qt 的事件循环彻底解耦。
        """
        # 退出只停直播行为 + 暂停音乐，服务和采集一律留着（热启动，改了设置好试）
        # pause 带上 from_exit：中台下次启动会自动恢复背景歌单，不用等控制台补发 resume
        for path in ("/live/off", "/ambient/pause", "/playback/stop"):
            try:
                payload = b'{"from_exit": true}' if path == "/ambient/pause" else b"{}"
                request = urllib.request.Request(
                    QUEUE + path, data=payload,
                    headers={"Content-Type": "application/json"}, method="POST")
                urllib.request.urlopen(request, timeout=2).read()
            except Exception:  # noqa: BLE001 - 退出时接口不通也要继续退
                _swallowed("except 块")
        log_action("退出程序", True, "只停直播行为和音乐，服务保留")
        log.info("[退出] 服务保持运行，只停了直播行为和音乐播放")
        # 退出前顺手备份数据：backup.run() 自带 24 小时限流，不会每次开关都堆一份
        try:
            import backup
            info = backup.run()
            if info.get("saved"):
                log.info(f"[备份] 退出前已备份：{'、'.join(info['saved'])}")
        except Exception as error:  # noqa: BLE001 - 备份失败不能挡住退出
            log.warning(f"[备份] 退出前备份失败：{error}")
        threading.Timer(0.8, lambda: os._exit(0)).start()
        # 退出就把所有悬浮窗带走，不留孤儿窗口
        try:
            self._close_all_floats()
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        try:
            self._save_pos()
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        try:
            if hasattr(self, "tray"):
                self.tray.hide()
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        try:
            self.close()
        except Exception:  # noqa: BLE001
            _swallowed("except 块")
        app = QApplication.instance()
        if app is not None:
            app.quit()


    def _show_from_tray(self):
        """从托盘把控制台叫到最前面。"""
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def _fit_once(self):
        """显示后按真实内容量一次卡片高度，左右列取较大的那个，量完锁死。"""
        if getattr(self, "_fit_done", False):
            return
        self._fit_done = True
        self._fit_cover()
        # 封面刚用 setFixedSize 定下来，布局最小尺寸还是旧值；等这一轮事件处理完再量，
        # 否则窗口会矮 80 像素，封面被挤进歌名/按钮区 —— 看着就是播放器在缩放。
        QTimer.singleShot(0, self._fit_apply)
        # 再补一次：字体/首次排版有时要几百毫秒才稳定，第二次只会在还需要加高时生效
        QTimer.singleShot(600, self._fit_apply)

    def _fit_apply(self):
        for layout in (self.player_card.layout(), self.left_col.layout(), self.layout()):
            if layout is not None:
                layout.invalidate()
                layout.activate()
        need = self.layout().minimumSize().height() + 16
        # 上限 1024：1080p 屏幕（可用高度约 1032）还留 8 像素余量，再高底栏会被任务栏吃掉
        need = max(760, min(1024, need))
        if abs(need - self.height()) > 2:
            self.setFixedSize(self._fixed_width, need)
            self._fixed_size = QSize(self._fixed_width, need)





    def _style_empty_player(self) -> None:
        """空播放器占位色也走令牌：暗色下不能是白块 + 灰字。"""
        palette = state.tokens()
        self.lyric.setStyleSheet(f"color:{palette['faint']}; font-size:12pt;")
        if hasattr(self, "cover"):
            self.cover.setStyleSheet(
                f"background:{palette['disabled_bg']}; border:1px dashed "
                f"{palette['border']}; border-radius:10px; color:{palette['faint']};"
                " font-size:26pt;")

    def _line(self):
        line = QFrame()
        line.setFixedHeight(1)
        line.setMaximumHeight(1)
        line.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        line.setStyleSheet(f"background:{state.tokens()['border']};")
        return line





    def resizeEvent(self, event):
        super().resizeEvent(event)
        # 任何外力（拖拽、贴边、系统缩放）想让窗口变大小，都按回去

        try:
            with open(os.path.join(HERE, "data", "window_size.log"), "a", encoding="utf-8") as handle:
                handle.write(f"{time.strftime('%H:%M:%S')} resize {self.width()}x{self.height()} "
                             f"q={event.size().width()}x{event.size().height()}\n")
        except OSError:
            _swallowed("except 块")
        self._fit_cover()

    # 背景歌单












    def _bounce_dot(self, dot, base=26):
        """色点弹一下，牌子常见的那个回弹效果。"""
        from PySide6.QtCore import QVariantAnimation

        anim = QVariantAnimation(self)
        anim.setDuration(260)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)

        def frame(value):
            import math
            grow = math.sin(math.pi * float(value)) * 9
            size = int(base + grow)
            dot.setFixedSize(size, size)
            dot.setStyleSheet(
                f"QPushButton{{background:{dot.property('accentColor')};"
                f"border:2px solid {state.tokens()['text']};border-radius:{size // 2}px;}}")

        anim.valueChanged.connect(frame)
        anim.finished.connect(lambda: dot.setFixedSize(base, base))
        anim.start(QVariantAnimation.DeleteWhenStopped)


    def _apply_accent(self, color):
        """把强调色套到所有控件上（动画每一帧都会调一次）。"""
        global ACCENT, STYLE
        if isinstance(color, QColor):
            color = color.name()
        ACCENT = color
        state.apply(accent=color)      # 控件读 console_state 里的那一份
        STYLE = style_qss(theme.palette(state.RESOLVED, color, CARD_ALPHA),
                          accent=color, card_alpha=CARD_ALPHA, font=theme.font_name())
        self.setStyleSheet(STYLE)
        if hasattr(self, "progress"):
            self.progress.setStyleSheet(self._progress_style(color))
        for widget in self.findChildren(ToggleSwitch):
            widget.update()
        for row in getattr(self, "rows", []):
            row.set_running(service_running(row.item))
        self.update()

    def set_accent(self, color):
        """换主题色：从当前色平滑过渡到新色，选中的圆点放大。"""
        from PySide6.QtCore import QEasingCurve, QVariantAnimation

        theme.update({"accent": color})
        THEME["accent"] = color
        state.THEME["accent"] = color
        self._accent_dots(color)
        animation = QVariantAnimation(self)
        animation.setDuration(220)
        animation.setStartValue(QColor(ACCENT))
        animation.setEndValue(QColor(color))
        animation.setEasingCurve(QEasingCurve.InOutQuad)
        animation.valueChanged.connect(self._apply_accent)
        animation.finished.connect(lambda: self._apply_accent(color))
        animation.start(QVariantAnimation.DeleteWhenStopped)
        self._accent_anim = animation

    def _accent_dots(self, color):
        """选中色点放大到 22，其余 18；边框用主题文字/卡片色区分。"""
        palette = state.tokens()
        for dot in getattr(self, "_accent_dots_widgets", []):
            chosen = dot.property("accentColor") == color
            dot.setFixedSize(22, 22)
            border = palette["text"] if chosen else palette["card"]
            dot.setStyleSheet(
                f"QPushButton{{background:{dot.property('accentColor')};border:2px solid "
                f"{border};border-radius:11px;}}")

    def pick_bg(self):
        from PySide6.QtWidgets import QFileDialog
        path, _ = QFileDialog.getOpenFileName(self, "选一张背景图", "",
                                              "图片 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if not path:
            return
        THEME["bg_image"] = path
        self.apply_theme({"bg_image": path})

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = self.rect()
        # 0.5px 内缩：把圆角边缘落在像素中心，抗锯齿才不会被窗口边缘裁掉
        path = QPainterPath()
        path.addRoundedRect(QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5), 18, 18)
        painter.setClipPath(path)
        pix = getattr(self, "_bg_pixmap", None)
        palette = state.tokens()
        if pix is not None and not pix.isNull():
            scaled = pix.scaled(self.size(), Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
            x = max(0, (scaled.width() - self.width()) // 2)
            y = max(0, (scaled.height() - self.height()) // 2)
            painter.drawPixmap(0, 0, scaled.copy(x, y, self.width(), self.height()))
            overlay = QColor(palette["card"])
            overlay.setAlpha(232)
            painter.fillPath(path, overlay)
        else:
            painter.fillPath(path, QColor(palette["window"]))
        # 1px 发丝边：盖住最外圈半透明像素，圆角看起来干净不毛糙
        painter.setClipping(False)
        painter.setPen(QPen(QColor(palette["border"]), 1))
        painter.setBrush(Qt.NoBrush)
        painter.drawPath(path)
        painter.end()
        super().paintEvent(event)

    def save(self):
        settings.set("song.require_gift", bool(self.require_gift.isChecked()))
        settings.set("song.moderator_free", bool(self.moderator_free.isChecked()))
        settings.set("gift.thanks_voice", bool(self.gift_voice.isChecked()))
        try:
            settings.set("song.cost", int(self.cost_label.text() or 0))
            save_reply_voice(bool(self.reply_voice.isChecked()))
            save_mic_enabled(bool(self.mic_enabled.isChecked()))
            post_json(QUEUE + "/ambient", {"enabled": bool(self.ambient_toggle.isChecked())})
            saved = {
                "require_gift": settings.get("song.require_gift"),
                "moderator_free": settings.get("song.moderator_free"),
                "gift_thanks_voice": settings.get("gift.thanks_voice"),
                "song_cost": settings.get("song.cost"),
            }
            if hasattr(self, "status"):
                self._set_status("已保存")
            rows = [
                ("语音回复", "开" if self.reply_voice.isChecked() else "关"),
                ("读麦克风", "开" if self.mic_enabled.isChecked() else "关"),
                ("背景歌单", self.status.text().replace("背景歌单：", "") or "未选择"),
                ("背景歌单自动播放", "开" if self.ambient_toggle.isChecked() else "关"),
                ("播放方式", {"random": "随机", "order": "顺序", "loop": "循环"}.get(
                    getattr(self, "_mode", "random"), "随机")),
                ("唱歌礼物", "开" if saved.get("require_gift") else "关"),
                ("房管唱歌免费", "开" if saved.get("moderator_free") else "关"),
                ("礼物感谢发语音", "开" if saved.get("gift_thanks_voice") else "关"),
                ("唱歌费用", str(saved.get("song_cost"))),
            ]
            dialog = SaveDialog(self, True, rows)
            try:
                dialog.exec()
            finally:
                if hasattr(dialog, "deleteLater"):
                    dialog.deleteLater()
        except Exception as error:  # noqa: BLE001
            if hasattr(self, "status"):
                self._set_status("保存失败")
            dialog = SaveDialog(self, False, [], str(error)[:200])
            try:
                dialog.exec()
            finally:
                if hasattr(dialog, "deleteLater"):
                    dialog.deleteLater()



def _single_instance() -> bool:
    """命名互斥量：控制台只许开一个。

    2026-11-01 实测同时跑起来两个控制台，关掉其中一个、另一个还在，
    用户看到的就是「点了退出，程序没退」。
    """
    try:
        import ctypes

        # 必须用 use_last_error=True 再读 get_last_error()：
        # 直接调 kernel32.GetLastError() 拿的是「线程最后错误码」，
        # CreateMutexW 之后只要中间插了别的 API 调用就被冲掉，
        # 结果就是第二个实例判不出重复、真的开出两个窗口（2026-11-06 验收复现）。
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "pymss_console")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            ctypes.windll.user32.MessageBoxW(
                None, "控制台已经开着一个了。\n要重开请先在托盘里退出旧的。",
                "大肥鱼直播控制台", 0x30)
            return False
        globals()["_CONSOLE_MUTEX"] = handle  # 留住句柄，进程退出才释放
    except Exception:  # noqa: BLE001
        return True  # 拿不到互斥量就别拦用户
    return True


def _prime_model_choices() -> None:
    """启动时同步一次 AstrBot 的模型清单：文字/识图/语音识别三个下拉一次填好，之后不再重读。

    用户要求（2026-11-10）：只在应用启动时同步，其他任何时候不重新拉取。
    读不到就只留「跟 AstrBot 当前默认」一项，不影响启动。
    """
    try:
        from lib import llm_pick
        from lib import settings as _settings
    except Exception as error:  # noqa: BLE001 - 导入失败就留默认项
        log.warning("[设置] 模型清单加载失败：%s", error)
        return
    for kind, key in (("chat", "llm.chat_provider"),
                      ("vision", "vision.provider")):
        try:
            _settings.SCHEMA[key]["choices"] = llm_pick.startup_choices(kind)
        except Exception as error:  # noqa: BLE001 - 单个下拉失败不影响其它
            log.warning("[设置] %s 的模型清单加载失败：%s", key, error)
    try:
        # 语音直连也选提供商（AstrBot 开了 provider_pool=["*"] 时池子里的都能用），
        # 第一项换成「跟文字聊天」，和「模型总览」里的说法保持一致。
        chat_rows = llm_pick.startup_choices("chat")
        _settings.SCHEMA["voice.direct_provider"]["choices"] = (
            [("", "跟文字聊天（默认）")] + [row for row in chat_rows if row[0]])
    except Exception as error:  # noqa: BLE001 - 读不到就只留默认项
        log.warning("[设置] 语音直连模型清单加载失败：%s", error)


def main():
    if not _single_instance():
        return 0
    app = QApplication(sys.argv)
    from lib import qt_quiet

    qt_quiet.install(printer=print)
    # 把 Qt 自己的警告写进日志：打包版是 windowed，qWarning 默认输出到 stderr（None），
    # 等于全部丢掉。托盘注册失败这类问题就是靠它才看得到（2026-11-06）。
    try:
        from PySide6.QtCore import qInstallMessageHandler

        def _qt_message(mode, context, message):
            try:
                log.warning("Qt：%s", message)
            except Exception:  # noqa: BLE001 - 日志失败不能影响 Qt
                _swallowed("except 块")

        qInstallMessageHandler(_qt_message)
    except Exception:  # noqa: BLE001 - 装不上就算了，别挡启动
        _swallowed("except 块")
    # 有托盘的程序不能让「最后一个窗口关了」直接退出：不然点一下叉、或者某个对话框一收，
    # 进程就没了，托盘图标也跟着消失（用户说的「托盘又不见了」有一半是这个）。
    app.setQuitOnLastWindowClosed(False)

    # UI 卡顿留证：主线程只要 3 秒没跑心跳，就把所有线程栈写进日志。
    # 「从任务栏恢复后拖不动」这种问题，光看日志看不出卡在哪一行，有了栈就能定位。
    def _install_hang_watch():
        import faulthandler
        import threading
        import time as _time

        beat = {"at": _time.time()}

        def _tick_beat():
            beat["at"] = _time.time()

        pulse = QTimer()
        pulse.setInterval(500)
        pulse.timeout.connect(_tick_beat)
        pulse.start()
        globals()["_HANG_PULSE"] = pulse

        def _watch():
            while True:
                _time.sleep(1.0)
                gap = _time.time() - beat["at"]
                if gap < 3.0:
                    continue
                beat["at"] = _time.time()
                try:
                    # apppaths 没有 data_dir()，数据目录一直是 app_dir()/data
                    # （写错过一次：看门狗线程一卡就崩在 AttributeError 上）
                    with open(os.path.join(_paths.app_dir(), "data", "console_hang.log"), "a",
                              encoding="utf-8") as handle:
                        handle.write("{} UI 线程卡了 {:.1f} 秒，栈：\n".format(_time.strftime("%Y-%m-%d %H:%M:%S"), gap))
                        faulthandler.dump_traceback(file=handle, all_threads=True)
                except OSError:
                    _swallowed("except 块")

        threading.Thread(target=_watch, daemon=True, name="ui-hang-watch").start()

    try:
        from lib import apppaths as _paths

        _install_hang_watch()
    except Exception:  # noqa: BLE001 - 看门狗装不上不能挡启动
        _swallowed("except 块")
    # 提示框是独立的顶层窗口，不吃主窗口的样式表；在应用层给它定一次白底，
    # 否则在这套半透明窗口上会显示成一块纯黑（2026-11-04 用户反馈）。
    app.setStyleSheet(app_chrome_qss())
    try:
        import fonts
        app.setFont(fonts.base_font(10.5))
    except Exception as error:  # noqa: BLE001 - 字体缺失就用默认，但要留一行
        print(f"[控制台] 字体加载失败，用默认字体：{str(error)[:60]}", flush=True)
    # 启动时把现有开关文件同步进设置注册表（只补没改过的项）
    try:
        from lib import settings as _settings
        _settings.import_legacy()
    except Exception as error:  # noqa: BLE001 - 导入失败不挡界面，留一行日志
        print(f"[控制台] 旧设置导入失败：{str(error)[:60]}", flush=True)
    _prime_model_choices()
    # 启动即把八字段主题令牌写给桌宠：用户这轮不改主题时，桌宠也要按当前
    # appearance/resolved_mode 取色，不能一直停在旧配色。写失败只记一行，不挡界面。
    try:
        theme.write_tokens()
    except Exception as error:  # noqa: BLE001 - 令牌写不出去不能挡界面
        log.warning("[主题] 启动令牌导出失败：%s", str(error)[:60])
    window = Console()
    window.show()
    # 开控制台就把没在跑的服务补起来：
    # 先让窗口画出来，1.5 秒后再去查端口、拉起缺失的，界面不卡。
    _QTimer_boot = __import__("PySide6.QtCore", fromlist=["QTimer"]).QTimer
    _QTimer_boot.singleShot(1500, window.ensure_services_started)
    # 等播放链路（8897 + 3003）真就绪再推麦克风、起采集，不再靠固定延时
    _QTimer_boot.singleShot(2000, window.after_services_ready)
    # 首次启动自检：等服务起来、界面稳定后再跑，避免和启动期的网络请求抢时间
    _QTimer_boot.singleShot(4000, window.refresh_setup_state)
    # 首次运行向导：只在真·第一次跑时弹一次（data 下没有 setup_state.json），
    # 弹之前先写标记，关掉/配完都不会再自动弹（2026-11-13 用户要求）。
    _QTimer_boot.singleShot(6000, window.maybe_show_first_run_wizard)
    # 调测入口：设了 DSH_OPEN_SETTINGS=1 就启动 3 秒后自动打开设置页，
    # 用来量「打开设置要多久」而不用手点（手动点总点不中那个齿轮）。
    if os.environ.get("DSH_OPEN_SETTINGS") == "1":
        from PySide6.QtCore import QTimer as _AutoQTimer

        _AutoQTimer.singleShot(3000, window.open_settings_dialog)
    # 调测入口：DSH_OPEN_THEME=1 直接开主题页（那个按钮是图标，脚本点不到）
    if os.environ.get("DSH_OPEN_THEME") == "1":
        from PySide6.QtCore import QTimer as _ThemeQTimer

        _ThemeQTimer.singleShot(3000, window.open_theme_dialog)
    # 调测入口：DSH_OPEN_WIZARD=1 就在主界面上直接开向导，不用手点设置页
    if os.environ.get("DSH_OPEN_WIZARD") == "1":
        from PySide6.QtCore import QTimer as _WizQTimer2

        _WizQTimer2.singleShot(3000, window.open_setup_wizard)
    # 窗口已经画出来了，再放开正常超时；首帧之前 get_json 只等 0.08 秒，
    # 这样中台没起时不会再拿 2 秒 × 6 个请求去换一个 13 秒的冷启动。
    import console_helpers as _helpers
    from PySide6.QtCore import QTimer as _QTimer

    _QTimer.singleShot(0, _helpers.finish_boot)
    code = app.exec()
    # 退出时把 QApplication 收在主线程：Qt 内部还有不带 Python 包装的 C++ 对象
    # （例如 QComboBox 弹层，带运行中的定时器）；留给 0.8 秒后的退出线程做
    # 进程级回收时，Qt 会在那个线程析构它们，报 killTimer / ~QObject 跨线程警告。
    # 和主窗口一起显式 deleteLater + 处理 DeferredDelete，别让后台线程收尾。
    app.deleteLater()
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return code


if __name__ == "__main__":
    raise SystemExit(main())