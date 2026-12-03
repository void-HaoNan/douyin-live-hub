"""控制台统一的无边框圆角外壳与二级窗口主题基类。

设置页最早是这么做的（`控制台.py::open_settings_dialog`）：透明背景 +
自绘圆角白底 + 无边框 + 空白处可拖动。注释里写着「遮罩会锯齿，自绘才干净」。

2026-11-12 抽出来给向导和主题页共用：审美规范 H15 要求参数只有一个来源，
三个窗口各写一份必然漂移——实际上向导和主题页当时就都漏了这套外壳，
一个方角带系统标题栏、一个方角带系统标题栏，跟主界面完全不像一套软件。

2026-11-17（M7）：所有二级窗口共用 ThemeAwareDialog。颜色一律来自 lib.theme
的语义令牌（dialog_qss 按当前 light/dark 生成），主题变化只重刷样式，不关窗口。
"""
from __future__ import annotations

from PySide6.QtCore import QRectF, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
)

import console_state as state
from console_icons import close_pixmap
from lib import theme

#: 卡片圆角 / 控件高度：与主界面保持同一套尺寸令牌
CARD_RADIUS = 16
CARD_INNER_RADIUS = 14
CONTROL_HEIGHT = 30
BUTTON_HEIGHT = 32
CONTROL_RADIUS = 9

#: 主题文件变化时二级窗口的兜底轮询间隔（毫秒）；广播到达时会立刻重刷
THEME_POLL_MS = 1200


def _theme_accent() -> str:
    try:
        return str(theme.accent())
    except Exception:  # noqa: BLE001 - 主题文件坏了也要能画出窗口
        return str(state.ACCENT)


def _card_alpha() -> int:
    """卡片不透明度：以主题文件为准，控制台运行态只作兜底。"""
    try:
        raw = theme.values().get("card_alpha")
    except Exception:  # noqa: BLE001
        raw = None
    if raw is None:
        raw = state.CARD_ALPHA
    try:
        return max(0, min(255, int(raw)))
    except (TypeError, ValueError):
        return 255


def resolved_appearance(mode: str | None = None) -> str:
    """把 light/dark/system 解析成实际的 light/dark。"""
    if mode in ("light", "dark"):
        return mode
    try:
        return str(theme.resolve(mode))
    except Exception:  # noqa: BLE001 - 主题模块异常时退回控制台运行态
        return "dark" if str(state.RESOLVED).lower() == "dark" else "light"


def font_family() -> str:
    """主题字体：改 theme.json 立即生效，不再只在启动时读一次。"""
    try:
        name = str(theme.font_name() or "")
    except Exception:  # noqa: BLE001
        name = ""
    if name:
        return name
    try:
        import fonts

        return str(fonts.install())
    except Exception:  # noqa: BLE001 - 没注册字体就用 Qt 默认
        return "Alibaba PuHuiTi"


def theme_signature() -> tuple:
    """主题“有没有变”的指纹；取不到时退回控制台运行态。"""
    try:
        return tuple(theme.signature())
    except Exception:  # noqa: BLE001
        return (str(state.ACCENT), str(state.APPEARANCE), str(state.RESOLVED),
                float(state.CHAT_FONT), str(state.BG_IMAGE))


def tokens(mode: str | None = None) -> dict:
    """当前主题的语义令牌（窗口、卡片、弹层、禁用…），界面只从这里取色。"""
    actual = resolved_appearance(mode)
    try:
        palette = dict(theme.palette(actual, _theme_accent(), _card_alpha()))
    except TypeError:  # 兼容旧签名（只有 mode/accent）
        palette = dict(theme.palette(actual, _theme_accent()))
    palette["mode"] = actual
    # 旧调用方/旧令牌名统一映射，避免 QSS 里出现第二个取色入口
    palette.setdefault("accent_tint", palette.get("accent_soft") or palette["accent"])
    palette.setdefault("accent_soft", palette["accent_tint"])
    palette.setdefault("input_text", palette.get("text", ""))
    palette.setdefault("menu", palette.get("popup", ""))
    palette.setdefault("menu_text", palette.get("popup_text", ""))
    palette.setdefault("menu_border", palette.get("popup_border", ""))
    palette.setdefault("menu_hover", palette["accent_tint"])
    palette.setdefault("menu_hover_text", palette.get("text", ""))
    palette.setdefault("tooltip", palette.get("popup", ""))
    palette.setdefault("tooltip_text", palette.get("popup_text", ""))
    palette.setdefault("tooltip_border", palette.get("popup_border", ""))
    palette.setdefault("scroll", palette.get("border", ""))
    palette.setdefault("scroll_hover", palette.get("faint") or palette.get("muted", ""))
    palette.setdefault("list_selected", palette["accent_tint"])
    palette.setdefault("list_selected_text", palette.get("text", ""))
    palette.setdefault("nav_text", palette.get("muted", ""))
    palette.setdefault("nav_selected_text", palette.get("accent_on", ""))
    palette.setdefault("primary_text", palette.get("accent_on", ""))
    palette.setdefault("accent_hover", palette.get("accent", ""))
    palette.setdefault("success", palette.get("accent_text", ""))
    return palette


def card_color(mode: str | None = None) -> str:
    """卡片底色：亮/暗都由语义令牌决定，二级窗口不再写死白卡。"""
    return str(tokens(mode)["card"])


def qcolor(value, alpha: int | None = None) -> QColor:
    """把令牌色（#rrggbb / #rrggbbaa / rgb() / rgba()）转成 QColor。

    QColor 不认 CSS 的 `rgba(r,g,b,a)` 字符串；覆盖层/半透明卡片都用得到，
    不能直接 QColor(token)。
    """
    text = str(value or "").strip()
    color = QColor()
    if text.lower().startswith(("rgb(", "rgba(")):
        inside = text[text.index("(") + 1:text.rindex(")")]
        parts = [part.strip() for part in inside.split(",")]
        try:
            color = QColor(int(float(parts[0])), int(float(parts[1])), int(float(parts[2])))
            if len(parts) > 3:
                raw_alpha = float(parts[3])
                color.setAlpha(round(raw_alpha * 255) if raw_alpha <= 1 else int(raw_alpha))
        except (TypeError, ValueError, IndexError):
            color = QColor()
    else:
        color = QColor(text)
    if not color.isValid():
        color = QColor("#000000")
    if alpha is not None:
        color.setAlpha(max(0, min(255, int(alpha))))
    return color


def attach_card_shell(dialog: QDialog, radius: int = CARD_RADIUS,
                      color: str | None = None) -> None:
    """给对话框套上「无边框圆角卡片」外壳，并支持拖动。

    颜色默认每次绘制都读当前主题令牌；显式传 color 时才固定（测试/特殊窗口）。
    普通 QDialog 也会装上主题轮询，主题变化后原地重刷样式，不关闭窗口。
    """
    dialog.setAttribute(Qt.WA_TranslucentBackground, True)
    dialog.setAttribute(Qt.WA_StyledBackground, True)
    dialog.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
    dialog._card_shell_color = color

    def _paint(_event) -> None:
        painter = QPainter(dialog)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setPen(Qt.NoPen)
        fixed = getattr(dialog, "_card_shell_color", None)
        painter.setBrush(qcolor(fixed or card_color()))
        path = QPainterPath()
        path.addRoundedRect(QRectF(dialog.rect()), radius, radius)
        painter.drawPath(path)

    dialog.paintEvent = _paint

    drag = {"pos": None}

    def _press(event) -> None:
        if event.button() == Qt.LeftButton:
            drag["pos"] = (event.globalPosition().toPoint()
                           - dialog.frameGeometry().topLeft())

    def _move(event) -> None:
        if drag["pos"] is not None and event.buttons() & Qt.LeftButton:
            dialog.move(event.globalPosition().toPoint() - drag["pos"])

    def _release(_event) -> None:
        drag["pos"] = None

    dialog.mousePressEvent = _press
    dialog.mouseMoveEvent = _move
    dialog.mouseReleaseEvent = _release

    if hasattr(dialog, "restyle"):
        return                       # ThemeAwareDialog 自己管重刷和轮询

    dialog._shell_qss = dialog_qss()
    dialog._sheet_extra = ""

    def _restyle() -> None:
        current = dialog.styleSheet()
        old = getattr(dialog, "_shell_qss", "")
        if old and current.startswith(old):
            dialog._sheet_extra = current[len(old):]
        dialog._shell_qss = dialog_qss()
        dialog.setStyleSheet(dialog._shell_qss + getattr(dialog, "_sheet_extra", ""))
        retint_dialog_icons(dialog)
        hook = getattr(dialog, "_theme_restyled", None)
        if callable(hook):
            try:
                hook()
            except Exception:  # noqa: BLE001, S110 - 子类补充重绘失败不影响主样式
                pass
        dialog.update()

    dialog.restyle = _restyle
    dialog._theme_signature = theme_signature()

    def _poll() -> None:
        current = theme_signature()
        if current != getattr(dialog, "_theme_signature", None):
            dialog._theme_signature = current
            _restyle()

    timer = QTimer(dialog)
    timer.setInterval(THEME_POLL_MS)
    timer.timeout.connect(_poll)
    timer.start()
    dialog._theme_timer = timer

    original_native = dialog.nativeEvent

    def _native(event_type, message):
        try:
            from lib import theme_bus

            if theme_bus.is_theme_message(message):
                _restyle()
                return True, 0
        except Exception:  # noqa: BLE001, S110 - 不是主题消息就交给 Qt
            pass
        return original_native(event_type, message)

    dialog.nativeEvent = _native


def retint_dialog_icons(dialog: QDialog) -> None:
    """主题变化后重染二级窗口里的自绘图标（关闭叉、复选框等）。"""
    palette = tokens()
    muted = str(palette.get("muted") or palette.get("text"))
    for button in dialog.findChildren(QPushButton):
        if button.property("themeIconKind") != "dialogClose":
            continue
        button.setIcon(QIcon(close_pixmap(muted, 26)))
        button.setIconSize(QSize(20, 20))
        button._theme_icon_color = muted


def dialog_qss(mode: str | None = None) -> str:
    """二级窗口样式：所有颜色都来自 lib.theme 的语义令牌。"""
    palette = tokens(mode)
    on_accent = palette["accent_on"]
    font = font_family()
    return (
        f'QWidget{{background:transparent;color:{palette["text"]};'
        f'font-family:"{font}";font-size:12pt;}}'
        "QDialog{background:transparent;}"
        f'QLabel{{font-size:12pt;color:{palette["text"]};background:transparent;}}'
        f'QLabel#sectionTitle{{font-size:12pt;font-weight:600;color:{palette["text"]};}}'
        f'QLabel#muted,QLabel#desc,QLabel#h,QLabel#k{{font-size:10.5pt;'
        f'color:{palette["muted"]};background:transparent;}}'
        f'QLabel#v{{color:{palette["text"]};background:transparent;}}'
        f'QLabel#warn{{color:{palette["danger"]};}}'
        f'QLabel#on{{color:{palette["success"]};}}'
        f'QLabel#off{{color:{palette["muted"]};}}'
        f'QFrame#card{{background:{palette["card"]};border:1px solid {palette["border"]};'
        f"border-radius:{CARD_INNER_RADIUS}px;}}"
        f'QLineEdit,QComboBox,QSpinBox{{background:{palette["input"]};'
        f'border:1px solid {palette["input_border"]};border-radius:{CONTROL_RADIUS}px;'
        f'padding:0 9px;font-size:12pt;color:{palette["input_text"]};'
        f"height:{CONTROL_HEIGHT}px;min-height:{CONTROL_HEIGHT}px;"
        f"max-height:{CONTROL_HEIGHT}px;}}"
        f'QLineEdit:hover,QComboBox:hover,QSpinBox:hover{{'
        f'border-color:{palette["accent_tint"]};}}'
        f'QLineEdit:focus,QComboBox:focus,QSpinBox:focus,QPlainTextEdit:focus,'
        f'QTextEdit:focus{{border-color:{palette["accent"]};}}'
        f'QLineEdit:disabled,QComboBox:disabled,QSpinBox:disabled{{'
        f'color:{palette["disabled"]};background:{palette["disabled_bg"]};'
        f'border-color:{palette["border"]};}}'
        "QComboBox::drop-down{border:none;background:transparent;width:22px;}"
        "QComboBox::down-arrow{image:none;width:0;height:0;}"
        f'QComboBox QAbstractItemView{{background:{palette["popup"]};'
        f'color:{palette["popup_text"]};border:1px solid {palette["popup_border"]};'
        f"border-radius:10px;padding:4px;outline:none;"
        f'selection-background-color:{palette["accent_tint"]};'
        f'selection-color:{palette["text"]};}}'
        f'QComboBox QAbstractItemView::item{{min-height:26px;padding:0 8px;'
        f'border-radius:6px;color:{palette["popup_text"]};}}'
        f'QComboBox QAbstractItemView::item:hover{{background:{palette["accent_tint"]};'
        f'color:{palette["text"]};}}'
        f'QComboBox QAbstractItemView::item:selected{{background:{palette["accent_tint"]};'
        f'color:{palette["text"]};}}'
        f'QComboBox QAbstractItemView::item:disabled{{color:{palette["disabled"]};}}'
        f'QPlainTextEdit,QTextEdit{{background:{palette["input"]};'
        f'border:1px solid {palette["input_border"]};border-radius:{CONTROL_RADIUS}px;'
        f'padding:6px 9px;font-size:12pt;color:{palette["input_text"]};}}'
        f'QPlainTextEdit:disabled,QTextEdit:disabled{{color:{palette["disabled"]};'
        f'background:{palette["disabled_bg"]};}}'
        f'QPushButton{{background:{palette["button"]};border:1px solid '
        f'{palette["button_border"]};border-radius:{CONTROL_RADIUS}px;padding:0 12px;'
        f'font-size:12pt;color:{palette["button_text"]};height:{CONTROL_HEIGHT}px;'
        f"min-height:{CONTROL_HEIGHT}px;max-height:{CONTROL_HEIGHT}px;}}"
        f'QPushButton:hover{{background:{palette["button_hover"]};}}'
        f'QPushButton:pressed{{background:{palette["button_pressed"]};}}'
        f'QPushButton:checked{{background:{palette["accent_tint"]};'
        f'border-color:{palette["accent"]};color:{palette["text"]};}}'
        f'QPushButton:disabled{{color:{palette["disabled"]};'
        f'background:{palette["disabled_bg"]};border-color:{palette["border"]};}}'
        f'QPushButton#primary{{background:{palette["accent"]};color:{on_accent};'
        f"border:none;height:{BUTTON_HEIGHT}px;min-height:{BUTTON_HEIGHT}px;"
        f"max-height:{BUTTON_HEIGHT}px;}}"
        f'QPushButton#primary:hover{{background:{palette["accent_hover"]};}}'
        f'QPushButton#primary:pressed{{background:{palette["accent_hover"]};}}'
        f'QPushButton#primary:disabled{{background:{palette["disabled_bg"]};'
        f'color:{palette["disabled"]};}}'
        f'QPushButton#stepperButton{{background:{palette["button"]};'
        f'border:1px solid {palette["button_border"]};border-radius:{CONTROL_RADIUS}px;'
        f'padding:0;height:{CONTROL_HEIGHT}px;min-height:{CONTROL_HEIGHT}px;'
        f'max-height:{CONTROL_HEIGHT}px;}}'
        f'QPushButton#stepperButton:hover{{background:{palette["button_hover"]};}}'
        f'QPushButton#stepperButton:disabled{{background:{palette["disabled_bg"]};'
        f'border-color:{palette["border"]};}}'
        "QPushButton#dialogClose{border:none;background:transparent;padding:0;"
        "min-height:28px;max-height:28px;}"
        f'QPushButton#dialogClose:hover{{background:{palette["button_hover"]};'
        "border-radius:14px;}"
        f'QListWidget#nav{{background:transparent;border:none;outline:none;'
        f'color:{palette["nav_text"]};}}'
        f'QListWidget#nav::item{{height:42px;padding:4px 10px;border-radius:9px;'
        f'color:{palette["nav_text"]};}}'
        f'QListWidget#nav::item:hover{{background:{palette["popup_hover"]};'
        f'color:{palette["text"]};}}'
        f'QListWidget#nav::item:selected{{background:{palette["accent"]};'
        f'color:{on_accent};}}'
        f'QListWidget{{background:{palette["list_bg"]};color:{palette["text"]};'
        f'border:1px solid {palette["border"]};border-radius:{CONTROL_RADIUS}px;'
        "outline:none;}"
        f'QListWidget::item{{color:{palette["text"]};padding:4px 6px;}}'
        f'QListWidget::item:hover{{background:{palette["list_hover"]};}}'
        f'QListWidget::item:selected{{background:{palette["list_selected"]};'
        f'color:{palette["list_selected_text"]};}}'
        f'QListWidget::item:disabled{{color:{palette["disabled"]};}}'
        f'QScrollArea{{background:transparent;border:none;}}'
        f'QMenu{{background:{palette["menu"]};border:1px solid {palette["menu_border"]};'
        "border-radius:8px;padding:6px;}"
        f'QMenu::item{{padding:6px 20px 6px 14px;border-radius:6px;'
        f'color:{palette["menu_text"]};font-size:11pt;}}'
        f'QMenu::item:selected{{background:{palette["menu_hover"]};'
        f'color:{palette["menu_hover_text"]};}}'
        f'QMenu::item:disabled{{color:{palette["disabled"]};}}'
        f'QMenu::separator{{height:1px;background:{palette["border"]};margin:4px 8px;}}'
        f'QToolTip{{background:{palette["tooltip"]};color:{palette["tooltip_text"]};'
        f'border:1px solid {palette["tooltip_border"]};border-radius:6px;'
        "padding:6px 8px;font-size:11pt;}"
        f'QSlider::groove:horizontal{{height:5px;background:{palette["border"]};'
        "border-radius:2px;}"
        f'QSlider::sub-page:horizontal{{background:{palette["accent"]};'
        "border-radius:2px;}"
        f'QSlider::handle:horizontal{{width:14px;height:14px;margin:-5px 0;'
        f'border-radius:7px;background:{palette["accent"]};}}'
        f'QSlider::handle:horizontal:disabled{{background:{palette["disabled"]};}}'
        f'QCheckBox{{font-size:12pt;color:{palette["text"]};spacing:8px;}}'
        f'QCheckBox::indicator{{width:36px;height:20px;border-radius:10px;'
        f'background:{palette["disabled_bg"]};}}'
        f'QCheckBox::indicator:checked{{background:{palette["accent"]};}}'
        # 滚动条：作用域限定在 QDialog 内，比调用方后追加的旧全局样式更具体
        "QDialog QScrollBar:vertical{background:transparent;width:8px;"
        "margin:2px 2px 2px 0;}"
        f'QDialog QScrollBar::handle:vertical{{background:{palette["scroll"]};'
        "border-radius:4px;min-height:36px;}"
        f'QDialog QScrollBar::handle:vertical:hover{{background:{palette["scroll_hover"]};}}'
        "QDialog QScrollBar::add-line:vertical,QDialog QScrollBar::sub-line:vertical"
        "{height:0;}"
        "QDialog QScrollBar::add-page,QDialog QScrollBar::sub-page"
        "{background:transparent;}"
        "QDialog QScrollBar:horizontal{background:transparent;height:8px;"
        "margin:0 2px 2px 2px;}"
        f'QDialog QScrollBar::handle:horizontal{{background:{palette["scroll"]};'
        "border-radius:4px;min-width:36px;}"
        f'QDialog QScrollBar::handle:horizontal:hover{{background:{palette["scroll_hover"]};}}'
        "QDialog QScrollBar::add-line:horizontal,QDialog QScrollBar::sub-line:horizontal"
        "{width:0;}"
    )


class ThemeAwareDialog(QDialog):
    """所有二级窗口的基类：共享外壳、令牌样式和主题热更新。

    主题变化时只调用 restyle()，不关闭窗口、不重置结果；定时器兜底系统深浅色
    在运行中切换，主题广播到达时也会立刻重刷。子类 setStyleSheet(dialog_qss()+额外)
    时，额外那段会在 restyle 后保留。
    """

    def __init__(self, parent=None, title: str = "", subtitle: str = "", card: bool = True):
        super().__init__(parent)
        if title:
            self.setWindowTitle(title)
        self._theme_subtitle = subtitle
        self._theme_card = bool(card)
        self._theme_signature = theme_signature()
        self._shell_qss = ""
        self._sheet_extra = ""
        self._set_style_impl = self.setStyleSheet

        def _set_style(sheet) -> None:
            sheet = "" if sheet is None else str(sheet)
            shell = self._shell_qss
            if shell and sheet.startswith(shell):
                self._sheet_extra = sheet[len(shell):]
            elif sheet:
                self._sheet_extra = sheet
            else:
                self._sheet_extra = ""
            self._set_style_impl(self._shell_qss + self._sheet_extra)

        self.setStyleSheet = _set_style

        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(THEME_POLL_MS)
        self._theme_timer.timeout.connect(self._poll_theme)
        if self._theme_card:
            attach_card_shell(self)
        self.restyle()
        self._theme_timer.start()

    def tokens(self) -> dict:
        return tokens()

    def restyle(self) -> None:
        """按当前主题重刷样式；子类可以覆写后调 super().restyle()。"""
        self._theme_signature = theme_signature()
        self._shell_qss = dialog_qss()
        self._set_style_impl(self._shell_qss + getattr(self, "_sheet_extra", ""))
        retint_dialog_icons(self)
        hook = getattr(self, "_theme_restyled", None)
        if callable(hook):
            try:
                hook()
            except Exception:  # noqa: BLE001, S110 - 子类补充重绘失败不影响主样式
                pass
        self.update()

    def _poll_theme(self) -> None:
        try:
            current = theme_signature()
        except Exception:  # noqa: BLE001 - 主题文件读不到就保持现状
            return
        if current != self._theme_signature:
            self.restyle()

    def nativeEvent(self, event_type, message):
        try:
            from lib import theme_bus

            if theme_bus.is_theme_message(message):
                self.restyle()
                return True, 0
        except Exception:  # noqa: BLE001, S110 - 非 Windows 消息就当普通事件
            pass
        return super().nativeEvent(event_type, message)


def dialog_header(dialog: QDialog, title: str, subtitle: str = "") -> QHBoxLayout:
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    text = QVBoxLayout()
    text.setSpacing(2)
    heading = QLabel(title)
    heading.setObjectName("sectionTitle")
    text.addWidget(heading)
    if subtitle:
        note = QLabel(subtitle)
        note.setObjectName("muted")
        text.addWidget(note)
    row.addLayout(text, 1)
    muted = str(tokens().get("muted"))
    close = QPushButton()
    close.setObjectName("dialogClose")
    close.setProperty("themeIconKind", "dialogClose")
    close.setIcon(QIcon(close_pixmap(muted, 26)))
    close._theme_icon_color = muted
    close.setIconSize(QSize(20, 20))
    close.setFixedSize(28, 28)
    close.setCursor(Qt.PointingHandCursor)
    close.clicked.connect(dialog.reject)
    row.addWidget(close)
    return row


def make_card(title: str, hint: str = ""):
    frame = QFrame()
    frame.setObjectName("card")
    frame.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
    outer = QVBoxLayout(frame)
    outer.setContentsMargins(14, 12, 14, 12)
    outer.setSpacing(8)
    heading = QLabel(title)
    heading.setObjectName("sectionTitle")
    outer.addWidget(heading)
    if hint:
        note = QLabel(hint)
        note.setObjectName("desc")
        note.setWordWrap(True)
        outer.addWidget(note)
    grid = QGridLayout()
    grid.setContentsMargins(0, 0, 0, 0)
    grid.setHorizontalSpacing(12)
    grid.setVerticalSpacing(8)
    grid.setColumnMinimumWidth(0, 142)
    grid.setColumnStretch(1, 1)
    outer.addLayout(grid)
    return frame, grid


def standard_button(text: str, primary: bool = False, width: int = 96) -> QPushButton:
    button = QPushButton(text)
    font = button.font()
    font.setPointSize(12)
    button.setFont(font)
    if primary:
        button.setObjectName("primary")
    actual_width = max(width, button.fontMetrics().horizontalAdvance(text) + 26)
    button.setFixedSize(actual_width, BUTTON_HEIGHT)
    return button


def confirm_dialog(parent: QDialog, title: str, text: str, accept_text: str = "确定") -> bool:
    dialog = ThemeAwareDialog(parent, title=title)
    outer = QVBoxLayout(dialog)
    outer.setContentsMargins(18, 16, 18, 16)
    outer.setSpacing(12)
    outer.addLayout(dialog_header(dialog, title))
    label = QLabel(text)
    label.setWordWrap(True)
    outer.addWidget(label)
    row = QHBoxLayout()
    row.addStretch(1)
    cancel = standard_button("取消")
    cancel.clicked.connect(dialog.reject)
    accept = standard_button(accept_text, primary=True)
    accept.clicked.connect(dialog.accept)
    row.addWidget(cancel)
    row.addWidget(accept)
    outer.addLayout(row)
    dialog.setMinimumWidth(360)
    try:
        return bool(dialog.exec())
    finally:
        dialog.deleteLater()


class VectorButton(QPushButton):
    def __init__(self, kind: str, parent=None):
        super().__init__(parent)
        self.kind = kind
        self.setObjectName("stepperButton")
        self.setFixedSize(32, 32)
        self.setCursor(Qt.PointingHandCursor)

    def paintEvent(self, event):
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        palette = tokens()
        color = palette["disabled"] if not self.isEnabled() else palette["muted"]
        painter.setPen(QPen(QColor(color), 1.8, Qt.SolidLine, Qt.RoundCap))
        center = self.rect().center()
        y = center.y() + 0.5
        painter.drawLine(center.x() - 5, y, center.x() + 5, y)
        if self.kind == "plus":
            painter.drawLine(center.x(), y - 5, center.x(), y + 5)
        painter.end()
