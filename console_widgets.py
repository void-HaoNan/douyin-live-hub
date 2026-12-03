"""控制台控件：标题栏、开关、加载圈、省略标签、滚动标签、服务行、列表行、下拉圆角弹层。

P7 拆分产物（第 1c 步）：原来都在 控制台.py 里。控件要用主题令牌和置顶标记，所以：
- 颜色一律读 `console_shell.tokens()`（语义令牌，换主题/字体跟着变）；
- 置顶标记走 `console_state.save_pin_flag`；
- 图标走 `console_icons`。
控制台仍然从本模块 import，旧引用一行不用改。
"""
from __future__ import annotations

import time
from typing import ClassVar

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QStyle,
    QStyledItemDelegate,
    QWidget,
)

from console_icons import (
    clothes_icon,
    pin_icon,
    settings_icon,
    svg_icon,
)
from console_shell import qcolor as theme_color
from console_shell import theme_signature as theme_tokens_signature
from console_shell import tokens as theme_tokens
from console_state import save_pin_flag


def popup_qss(palette: dict | None = None) -> str:
    """下拉弹层的选项/滚动条样式：颜色只从语义令牌取。

    列表本身必须透明：弹层底色只有 `_RoundedPopupBG` 一处，选项默认也不铺底，
    悬停/选中由 `_ComboItemDelegate` 画圆角，QSS 再铺一层就会露出方角。
    """
    palette = palette or theme_tokens()
    return (
        f'QListView,QAbstractItemView{{background:transparent;'
        f'color:{palette["popup_text"]};border:none;outline:none;'
        f'alternate-background-color:transparent;'
        f'selection-background-color:transparent;'
        f'selection-color:{palette["text"]};}}'
        f'QListView::item,QAbstractItemView::item{{min-height:26px;padding:0 8px;'
        f'border-radius:6px;background:transparent;color:{palette["popup_text"]};}}'
        f'QListView::item:hover,QAbstractItemView::item:hover{{'
        f'background:transparent;color:{palette["text"]};}}'
        f'QListView::item:selected,QAbstractItemView::item:selected{{'
        f'background:transparent;color:{palette["text"]};}}'
        f'QListView::item:disabled,QAbstractItemView::item:disabled{{'
        f'color:{palette["disabled"]};}}'
        "QScrollBar:vertical{background:transparent;width:8px;margin:2px;}"
        f'QScrollBar::handle:vertical{{background:{palette["scroll"]};'
        "border-radius:4px;min-height:32px;}"
        f'QScrollBar::handle:vertical:hover{{background:{palette["scroll_hover"]};}}'
        "QScrollBar::add-line:vertical,QScrollBar::sub-line:vertical{height:0;}"
        "QScrollBar::add-page,QScrollBar::sub-page{background:transparent;}"
        "QScrollBar:horizontal{background:transparent;height:6px;margin:2px;}"
        f'QScrollBar::handle:horizontal{{background:{palette["scroll"]};'
        "border-radius:3px;min-width:24px;}"
        "QScrollBar::add-line:horizontal,QScrollBar::sub-line:horizontal{width:0;}"
    )


class _ComboItemDelegate(QStyledItemDelegate):
    """下拉选项自绘：选中/悬停用 accent_tint，正文/禁用用语义令牌。

    QComboBox 的内部列表（QComboBoxListView）不吃 QSS 的 ::item 背景，
    默认代理还会给未选中行铺一层系统 Base 白底，暗色主题下就成了
    「白底浅字」。这里完全按令牌画圆角底、图标和文字，不再调默认代理。
    """

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width(), max(28, size.height()))

    def paint(self, painter, option, index) -> None:
        from PySide6.QtCore import QRect, Qt
        from PySide6.QtGui import QIcon

        palette = theme_tokens()
        disabled = not bool(index.flags() & Qt.ItemIsEnabled)
        active = bool(option.state & (QStyle.State_Selected | QStyle.State_HasFocus
                                     | QStyle.State_MouseOver))
        rect = option.rect.adjusted(2, 1, -2, -1)
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing, True)
        if active:
            painter.setPen(Qt.NoPen)
            painter.setBrush(QColor(palette["accent_tint"]))
            painter.drawRoundedRect(rect, 6, 6)
        color = QColor(palette["disabled"] if disabled else palette["popup_text"])
        painter.setFont(option.font)
        painter.setPen(color)
        left = rect.left() + 8
        icon = index.data(Qt.DecorationRole)
        if isinstance(icon, QIcon) and not icon.isNull():
            icon_size = 16
            icon_rect = QRect(left, rect.center().y() - icon_size // 2,
                              icon_size, icon_size)
            icon.paint(painter, icon_rect)
            left += icon_size + 8
        text = str(index.data(Qt.DisplayRole) or "")
        width = max(10, rect.right() - left + 1)
        shown = painter.fontMetrics().elidedText(text, Qt.ElideRight, width)
        painter.drawText(QRect(left, rect.top(), width, rect.height()),
                         Qt.AlignLeft | Qt.AlignVCenter, shown)
        painter.restore()


class _RoundedPopupBG(QObject):
    """给下拉弹出层手画四角圆角底，列表/选项保持透明叠在上面。

    Qt 不会给 QComboBox 的内部弹出容器应用 border-radius。以前用 1-bit
    setMask 裁列表的方角，边缘只有全透明/全不透明，圆角会锯齿；现在只画
    抗锯齿圆角底和令牌边框，不做窗口遮罩。
    """

    def __init__(self, target, radius: int = 12, alpha: int = 255):
        super().__init__(target)
        self._radius = radius
        self._alpha = alpha

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Paint:
            palette = theme_tokens()
            painter = QPainter(obj)
            painter.setRenderHint(QPainter.Antialiasing, True)
            rect = QRectF(obj.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            rad = max(0.0, min(float(self._radius),
                               rect.width() / 2.0, rect.height() / 2.0))
            path = QPainterPath()
            path.addRoundedRect(rect, rad, rad)
            fill = QColor(palette["popup"])
            fill.setAlpha(self._alpha)
            painter.fillPath(path, fill)
            painter.setPen(QPen(QColor(palette["popup_border"]), 1))
            painter.drawPath(path)
            painter.end()
        return False


def _apply_popup_theme(combo) -> None:
    try:
        view = combo.view()
        view.setStyleSheet(popup_qss())
        pop = view.window()
        if not pop.property("_rounded_popup_transparent"):
            # 长列表的上下滚动指示条也会铺方底，一起设透明，圆角才不会被盖住。
            pop.setStyleSheet(
                "QComboBoxPrivateContainer{background:transparent;border:none;}"
                "QComboBoxPrivateScroller{background:transparent;border:none;}")
            pop.setProperty("_rounded_popup_transparent", True)
    except Exception:  # noqa: BLE001, S110 - 弹层装不上样式只是颜色旧一点
        pass


def install_rounded_popup(combo) -> None:
    """把下拉弹层设成「透明容器 + 手画圆角底」，并去掉系统描边和阴影。

    主控台的游戏模式、设置对话框的直播模式和屏幕识别都走这一个入口。
    只给容器设透明、却不装这个 filter 的话，弹层就是一块透明的板子——
    设置里那两个下拉框之前就是这么变成透明的。
    """
    if getattr(combo, "_rounded_popup_installed", False):
        return
    combo._rounded_popup_installed = True
    try:
        view = combo.view()
        view.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        view.setFrameShape(QFrame.NoFrame)
        view.setItemDelegate(_ComboItemDelegate(view))
        pop = view.window()
        pop.setAttribute(Qt.WA_TranslucentBackground, True)
        pop.setWindowFlags(pop.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint)
        pop.installEventFilter(_RoundedPopupBG(pop))
        view.setStyleSheet(popup_qss())
        _apply_popup_theme(combo)
        original_show = combo.showPopup

        def _show() -> None:
            _apply_popup_theme(combo)
            original_show()

        combo.showPopup = _show
    except Exception:  # noqa: BLE001 - 装不上圆角只是弹层方一点，不能拦住下拉框
        return


def _section_font():
    from PySide6.QtGui import QFont

    from console_shell import font_family

    font = QFont(font_family(), 12)
    font.setWeight(QFont.Medium)
    font.setBold(True)
    return font


class CoverBadge(QLabel):
    """封面中央的播放/暂停提示：白玻璃圆角 + 主题色图标，自绘不受字体影响。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._paused = True
        self.setFixedSize(68, 68)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)

    def set_paused(self, paused: bool) -> None:
        self._paused = bool(paused)
        self.update()

    def paintEvent(self, event) -> None:
        from PySide6.QtCore import QPointF, QRectF
        from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        palette = theme_tokens()
        rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
        path = QPainterPath()
        path.addRoundedRect(rect, 20, 20)
        glass = theme_color(palette["card"])
        glass.setAlpha(242)
        painter.fillPath(path, glass)
        border = QColor(palette["border"])
        border.setAlpha(90)
        painter.setPen(QPen(border, 1.0))
        painter.drawPath(path)
        painter.setPen(Qt.NoPen)
        painter.setBrush(QColor(palette["accent"]))
        if self._paused:
            # 暂停态显示两条竖杠
            painter.drawRoundedRect(QRectF(24, 22, 6.5, 24), 2.0, 2.0)
            painter.drawRoundedRect(QRectF(37.5, 22, 6.5, 24), 2.0, 2.0)
        else:
            # 播放态显示三角：左竖边 + 右侧尖角，几何点写死，别再拿矩形角拼
            triangle = QPolygonF([QPointF(26.0, 20.0),
                                  QPointF(26.0, 48.0),
                                  QPointF(47.0, 34.0)])
            painter.drawPolygon(triangle)


class ClickLabel(QLabel):
    """点一下就回调的标签：标题栏余额手动刷新用。"""

    clicked = Signal()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton and self.rect().contains(
                event.position().toPoint()):
            self.clicked.emit()
        super().mouseReleaseEvent(event)


class TitleBar(QWidget):
    """无边框窗口的自定义标题栏：可拖动，右上角置顶、主题、设置、关闭。"""

    def __init__(self, title: str, parent=None, on_theme=None, on_settings=None,
                 on_balance_click=None):
        super().__init__(parent)
        self._drag = None
        self._on_theme = on_theme
        self._on_settings = on_settings
        self.setFixedHeight(30)
        self.setObjectName("titleBar")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        label = QLabel(title)
        label.setObjectName("windowTitle")
        label.setFixedHeight(24)
        label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        layout.addWidget(label)
        layout.addStretch(1)
        # 余额：右上角常驻（和底栏的「今日花费」分开，底栏那点宽度挤两行会截断歌名）
        # 点一下立即刷新（记账服务平时 60 秒才拉一次，等不及就点它）
        self.balance = ClickLabel("") if callable(on_balance_click) else QLabel("")
        self.balance.setObjectName("titleMeta")
        self.balance.setFixedHeight(24)
        self.balance.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.balance.setToolTip("DeepSeek 官方余额，平时 60 秒刷新一次；点一下立即刷新")
        if callable(on_balance_click):
            self.balance.setCursor(Qt.PointingHandCursor)
            self.balance.clicked.connect(on_balance_click)
        layout.addWidget(self.balance, 0, Qt.AlignVCenter)
        self.pin_btn = QPushButton("")
        self.pin_btn.setIconSize(QSize(16, 16))
        self.pin_btn.setObjectName("windowPin")
        self.pin_btn.setCheckable(True)
        self.pin_btn.setFixedSize(24, 24)
        self.pin_btn.setCursor(Qt.PointingHandCursor)
        self.pin_btn.setToolTip("窗口置顶")
        self.pin_btn.toggled.connect(self._toggle_pin)
        layout.addWidget(self.pin_btn, 0, Qt.AlignVCenter)
        self.settings_btn = None
        self.theme_btn = None
        if callable(on_settings):
            settings_btn = QPushButton("")
            settings_btn.setIconSize(QSize(16, 16))
            settings_btn.setObjectName("windowSettings")
            settings_btn.setFixedSize(24, 24)
            settings_btn.setCursor(Qt.PointingHandCursor)
            settings_btn.setToolTip("设置")
            settings_btn.clicked.connect(on_settings)
            layout.addWidget(settings_btn, 0, Qt.AlignVCenter)
            self.settings_btn = settings_btn
        if callable(on_theme):
            theme_btn = QPushButton("")
            theme_btn.setIconSize(QSize(16, 16))
            theme_btn.setObjectName("windowTheme")
            theme_btn.setFixedSize(24, 24)
            theme_btn.setCursor(Qt.PointingHandCursor)
            theme_btn.setToolTip("主题设置")
            theme_btn.clicked.connect(on_theme)
            layout.addWidget(theme_btn, 0, Qt.AlignVCenter)
            self.theme_btn = theme_btn
        self.close_btn = QPushButton("")
        self.close_btn.setIconSize(QSize(12, 12))
        self.close_btn.setObjectName("windowClose")
        self.close_btn.setFixedSize(24, 24)
        self.close_btn.setCursor(Qt.PointingHandCursor)
        self.close_btn.clicked.connect(self._close_window)
        layout.addWidget(self.close_btn, 0, Qt.AlignVCenter)
        self._icon_signature = None
        self._apply_theme_icons()
        self._icon_timer = QTimer(self)
        self._icon_timer.setInterval(1200)
        self._icon_timer.timeout.connect(self._poll_theme_icons)
        self._icon_timer.start()

    def _apply_theme_icons(self) -> None:
        """标题栏图标按当前主题重染：主题色/字体文件变化不重启窗口也能跟上。"""
        palette = theme_tokens()
        text = str(palette["text"])
        muted = str(palette["muted"])
        accent = str(palette["accent"])
        self.pin_btn.setIcon(pin_icon(accent if self.pin_btn.isChecked() else muted, 16))
        if self.settings_btn is not None:
            self.settings_btn.setIcon(settings_icon(muted, 16))
        if self.theme_btn is not None:
            self.theme_btn.setIcon(clothes_icon(muted, 16))
        self.close_btn.setIcon(svg_icon("close", muted if muted else text, 12))
        self._icon_signature = theme_tokens_signature()

    def _poll_theme_icons(self) -> None:
        if theme_tokens_signature() != self._icon_signature:
            self._apply_theme_icons()

    def set_pinned(self, on: bool) -> None:
        if self.pin_btn.isChecked() != bool(on):
            self.pin_btn.setChecked(bool(on))
        else:
            self._toggle_pin(bool(on))

    def _toggle_pin(self, on: bool) -> None:
        """置顶统一走 lib.win_top.set_topmost（和两个悬浮窗同一套 SetWindowPos 逻辑，
        改窗口标志会重建窗口、界面会闪，所以直接改 Z 序）。"""
        save_pin_flag(bool(on))
        self._apply_theme_icons()
        window = self.window()
        if not window:
            return
        from lib import win_top
        win_top.set_topmost(window, bool(on))

    def _close_window(self):
        """叉叉只隐藏到托盘，真要退出走托盘菜单的「退出程序」。"""
        window = self.window()
        if window:
            window.hide()

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            # 不用 windowHandle().startSystemMove()：它进的是系统模态移动循环，
            # 窗口从托盘/最小化恢复后调用会卡住整个界面（表现为「拖不动、像卡死」，
            # 2026-11-06 用户必现）。这里改回自己跟手移动，任何窗口状态都稳。
            window = self.window()
            if window is not None:
                self._drag = event.globalPosition().toPoint() - window.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._drag is not None and event.buttons() & Qt.LeftButton:
            self.window().move(event.globalPosition().toPoint() - self._drag)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        super().mouseReleaseEvent(event)


class NoWheelCombo(QComboBox):
    """滚轮不切选项的下拉框 + 完整名称提示。

    设置页里滚页面时，鼠标划过下拉就被滚轮改了选项（识别方案尤其容易误触）。
    这里把滚轮事件让给父级的滚动区，改选项只能点开下拉点。

    2026-11-14 用户反馈：弹层里「实时语音识别 · 大模型 1.0」被截成
    「实时语音识...型 1.0」。修法两条：
    1. 弹层宽度按最长一项撑开（不再受侧栏宽度限制）；
    2. 每一项和收起来的框都挂完整名称 tooltip，悬停可看全。
    """

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        # 箭头自己画：QSS 的 down-arrow 只能放死图片，换主题染不了色。
        # 这里隐藏系统箭头，paintEvent 用当前令牌画矢量折线。
        self.setStyleSheet("QComboBox::drop-down{border:none;background:transparent;width:22px;}"
                           "QComboBox::down-arrow{image:none;width:0;height:0;}")
        try:
            # 项目硬规则：任何下拉都要挂统一圆角弹层，否则暗色下弹层是一块系统白板。
            install_rounded_popup(self)
        except Exception:  # noqa: BLE001, S110 - 弹层装不上不影响下拉本身
            pass
        try:
            # 收起状态也给悬停提示：当前选中的完整文字
            self.currentTextChanged.connect(self.setToolTip)
            self.setToolTip(self.currentText())
        except Exception:  # noqa: BLE001, S110 - 提示装不上不影响选择
            pass

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        palette = theme_tokens()
        color = palette["disabled"] if not self.isEnabled() else palette["muted"]
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        pen = QPen(QColor(color), 1.6, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
        painter.setPen(pen)
        cx = self.width() - 13.0
        cy = self.height() / 2.0
        half = 4.0
        painter.drawLine(QPointF(cx - half, cy - 2.0), QPointF(cx, cy + 2.2))
        painter.drawLine(QPointF(cx, cy + 2.2), QPointF(cx + half, cy - 2.0))
        painter.end()

    # 2026-11-14：不再覆写 addItem。之前给每一项挂 tooltip，弹层撑宽后又多一层黑气泡，
    # 白列表 + 黑气泡看着割裂、字也看不清。要看全文时鼠标停在收起状态的框上即可，
    # 那条提示走应用级 QToolTip 样式（白底、深灰字、圆角）。

    def showPopup(self) -> None:
        super().showPopup()
        try:
            view = self.view()
            popup = view.window()
            # 弹层按最长一项撑宽，留 40px 给勾选/内边距
            need = view.sizeHintForColumn(0) + 40
            popup.setMinimumWidth(max(need, self.width()))
        except Exception:  # noqa: BLE001, S110 - 撑不开也只是省略，不影响选择
            pass

    def wheelEvent(self, event) -> None:
        event.ignore()


class ToggleSwitch(QWidget):
    """iOS 风格开关：灰轨道 + 白滑块，选中变蓝。"""

    def __init__(self, checked: bool = True, on_change=None) -> None:
        super().__init__()
        self._checked = checked
        self._on_change = on_change
        self.setFixedSize(46, 26)
        self.setCursor(Qt.PointingHandCursor)

    def isChecked(self) -> bool:
        return self._checked

    def setChecked(self, value: bool) -> None:
        self._checked = bool(value)
        self.update()

    def mousePressEvent(self, event) -> None:
        self._checked = not self._checked
        self.update()
        if callable(self._on_change):
            self._on_change(self._checked)

    def paintEvent(self, _event) -> None:
        from PySide6.QtGui import QColor, QPainter

        palette = theme_tokens()
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        track = QColor(palette["accent"]) if self._checked else QColor(palette["border"])
        if self._checked:
            knob = theme_color(palette["card"] if palette.get("mode") == "light"
                               else palette["text"])
        else:
            knob = theme_color(palette["muted"])
        painter.setPen(Qt.NoPen)
        painter.setBrush(track)
        painter.drawRoundedRect(0, 0, 46, 26, 13, 13)
        painter.setBrush(knob)
        x = 22 if self._checked else 2
        painter.drawEllipse(x, 2, 22, 22)


class Spinner(QWidget):
    """状态栏里的小加载圈：后台任务在跑时转，跑完停。"""

    def __init__(self, size: int = 16):
        super().__init__()
        self._angle = 0
        self.setFixedSize(size, size)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self.hide()

    def _tick(self) -> None:
        self._angle = (self._angle + 30) % 360
        self.update()

    def start(self) -> None:
        self.show()
        if not self._timer.isActive():
            self._timer.start(40)

    def stop(self) -> None:
        self._timer.stop()
        self.hide()

    def paintEvent(self, _event) -> None:
        from PySide6.QtGui import QColor, QPainter, QPen

        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        pen = QPen(QColor(theme_tokens()["accent"]), 2.0)
        pen.setCapStyle(Qt.RoundCap)
        painter.setPen(pen)
        rect = self.rect().adjusted(2, 2, -2, -2)
        painter.drawArc(rect, -self._angle * 16, 100 * 16)


class ElidedLabel(QLabel):
    """单行文字放不下时右边打省略号，而不是像 QLabel 那样两边一起切掉。

    状态栏用：窗口宽度固定，歌名一长，居中显示会被两端裁掉半个字，
    看起来像「背景歌单」变成了「歌单」。text() 仍返回完整文字，别的逻辑照旧读原文。
    """

    def paintEvent(self, _event) -> None:
        from PySide6.QtGui import QPainter

        painter = QPainter(self)
        metrics = painter.fontMetrics()
        shown = metrics.elidedText(self.text(), Qt.ElideRight, max(8, self.width() - 2))
        painter.setPen(self.palette().color(self.foregroundRole()))
        painter.drawText(self.rect(), int(self.alignment()) | Qt.AlignVCenter, shown)


class StatusBar(ElidedLabel):
    """底部状态栏：一个标签，两路内容（动作消息 / 背景信息），按优先级显示。

    为什么需要它：状态栏是全窗口唯一的公共出口，谁都能写。以前没有任何仲裁，
    背景歌单轮询会把刚出现的「保存成功」「重启失败」直接顶掉，
    文字长度来回变，视觉上就是一直在抽搐。
    """

    AMBIENT = 0
    INFO = 10
    ACTION = 20
    WARN = 30
    ERROR = 40

    #: 各优先级消息的存活期（秒）；ambient 不参与计时
    TTL: ClassVar[dict] = {0: 0.0, 10: 5.0, 20: 5.0, 30: 8.0, 40: 10.0}

    def __init__(self, text: str = "", parent=None) -> None:
        super().__init__(text, parent)
        self._ambient = str(text or "")
        self._action = ""
        self._level = 0
        self._until = 0.0
        self._shown = None
        self._timer = QTimer(self)
        self._timer.setInterval(250)
        self._timer.timeout.connect(self._tick)
        self._timer.start()

    # ---- 对外接口 ----
    def set_ambient(self, text: str) -> None:
        """背景信息（歌单、花费这类长期状态）；有动作消息时先不显示。"""
        text = str(text or "")
        if text == self._ambient:
            return
        self._ambient = text
        self._render()

    def show_action(self, text: str, level: int | None = None, ttl: float | None = None) -> None:
        """动作消息：保存、重启、音量、报错。级别越高越优先。"""
        text = str(text or "")
        if not text:
            return
        if level is None:
            level = self._guess_level(text)
        # 低级别不许盖掉还没过期的高级消息
        if level < self._level and time.time() < self._until:
            return
        self._action = text
        self._level = level
        self._until = time.time() + (self.TTL.get(level, 5.0) if ttl is None else float(ttl))
        self._render()

    def setText(self, text: str) -> None:
        """老代码直接 setText 也能享受优先级：按文字里的关键字自动判级别。"""
        self.show_action(text)

    def clear_action(self) -> None:
        self._action = ""
        self._level = 0
        self._until = 0.0
        self._render()

    # ---- 内部 ----
    @staticmethod
    def _guess_level(text: str) -> int:
        if any(word in text for word in ("失败", "错误", "异常", "不可用", "没起来")):
            return StatusBar.ERROR
        if any(word in text for word in ("退回", "跳过", "未开启", "缺", "警告")):
            return StatusBar.WARN
        return StatusBar.INFO

    def _tick(self) -> None:
        if self._action and time.time() >= self._until:
            self._action = ""
            self._level = 0
            self._render()

    def _render(self) -> None:
        active = self._action if (self._action and time.time() < self._until) else ""
        text = active or self._ambient
        if text == self._shown:
            return                      # 文字没变就别重绘，抽搐就是这么来的
        self._shown = text
        super().setText(text)


class ScrollingLabel(QLabel):
    """歌名太长时像跑马灯一样横向滚动，短名字就居中显示。"""

    def __init__(self, text="", parent=None, gap=48, step=1, interval=30):
        super().__init__(text, parent)
        self._full = text
        self._offset = 0
        self._pause = 0
        self._gap = gap
        self._step = step
        self.setAlignment(Qt.AlignCenter)
        self._timer = QTimer(self)
        self._timer.setInterval(interval)
        self._timer.timeout.connect(self._advance)
        self._timer.start()

    def setText(self, text):
        self._full = text or ""
        super().setText(self._full)
        self._offset = 0
        self._pause = 30
        self.update()

    def _text_width(self):
        from PySide6.QtGui import QFontMetrics
        return QFontMetrics(self.font()).horizontalAdvance(self._full)

    def _advance(self):
        if not self.isVisible():
            return          # 看不见就不滚，30ms 一次的定时器空转没必要
        if not self._full:
            return
        if self._text_width() <= self.width():
            if self._offset:
                self._offset = 0
                self.update()
            return
        if self._pause > 0:
            self._pause -= 1
            return
        self._offset += self._step
        if self._offset > self._text_width() + self._gap:
            self._offset = 0
            self._pause = 30
        self.update()

    def mousePressEvent(self, event):
        """顶部一条（标题栏 + 左右留白）都能拖动窗口，按钮区域交给按钮自己。"""
        if event.button() == Qt.LeftButton and event.position().y() <= 56:
            window = self.window()
            if window is not None:
                # 同样不用 startSystemMove：系统模态移动循环在窗口恢复后会卡界面
                self._drag = event.globalPosition().toPoint() - window.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        drag = getattr(self, "_drag", None)
        if drag is not None and event.buttons() & Qt.LeftButton:
            window = self.window()
            if window is not None:
                window.move(event.globalPosition().toPoint() - drag)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        super().mouseReleaseEvent(event)

    def paintEvent(self, event):
        from PySide6.QtGui import QPainter
        if self._text_width() <= self.width():
            super().paintEvent(event)
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setFont(self.font())
        painter.setPen(self.palette().color(self.foregroundRole()))
        height = self.height()
        metrics = painter.fontMetrics()
        baseline = (height + metrics.ascent() - metrics.descent()) // 2
        width = self._text_width()
        x = -self._offset
        painter.drawText(x, baseline, self._full)
        painter.drawText(x + width + self._gap, baseline, self._full)
        painter.end()


class ServiceRow(QWidget):
    """一个服务：状态点 + 名字 + 重启。"""

    def __init__(self, item, on_restart):
        super().__init__()
        self.item = item
        self.on_restart = on_restart
        self.setMinimumHeight(36)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 2, 0, 2)
        row.setSpacing(4)
        self.dot = QLabel("●")
        self.dot.setStyleSheet("font-size:7pt;")
        row.addWidget(self.dot)
        label = QLabel(item["name"])
        label.setObjectName("name")
        label.setWordWrap(False)
        row.addWidget(label, 1)
        self.button = QPushButton("重启")
        self.button.setObjectName("pill")
        self.button.setFixedSize(44, 24)
        self.button.setStyleSheet("QPushButton{font-size:10pt; padding:0;}")
        self.button.clicked.connect(lambda: self.on_restart(self.item))
        row.addWidget(self.button)
        self.running = False
        # 先按「没起」画：这里查端口要等超时，10 个服务叠起来就是 2.5 秒。
        # 真实状态交给 _tick 用后台缓存刷，窗口出来后一秒内就准了。
        self.set_running(False)

    def set_blocked(self, reason: str = "") -> None:
        """服务被策略关掉（比如游戏模式禁翻唱）：灰点 + 禁用按钮 + 提示原因。"""
        self.running = False
        self._apply_dot()
        self.button.setEnabled(False)
        self.button.setText("禁用")
        if reason:
            self.setToolTip(reason)

    def _apply_dot(self) -> None:
        palette = theme_tokens()
        color = palette["accent"] if self.running else palette["disabled"]
        self.dot.setStyleSheet(f"color:{color}; font-size:7pt;")

    def set_running(self, running):
        self.running = bool(running)
        self._apply_dot()


class _PickRow(QWidget):
    """列表里的一行：缩略图 + 名字，可点。"""

    from PySide6.QtCore import Signal
    clicked = Signal()

    def __init__(self, name, cover="", parent=None, height=52, current=False):
        super().__init__(parent)
        self.setObjectName("pickRow")
        self.setAttribute(Qt.WA_StyledBackground, True)
        self.setFixedHeight(height)
        self.setCursor(Qt.PointingHandCursor)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 6)
        layout.setSpacing(10)
        self.thumb = QLabel()
        self.thumb.setFixedSize(40, 40)
        layout.addWidget(self.thumb, 0, Qt.AlignVCenter)
        self.title = QLabel(name + ("   · 使用中" if current else ""))
        self.title.setObjectName("rowName")
        self.title.setTextInteractionFlags(Qt.NoTextInteraction)
        layout.addWidget(self.title, 1, Qt.AlignVCenter)
        self.cover = cover
        self._current = bool(current)
        self.restyle()

    def restyle(self) -> None:
        """主题变化时重取令牌：缩略图底与当前项文字不能停在旧色。"""
        palette = theme_tokens()
        self.thumb.setStyleSheet(
            f"background:{palette['popup_hover']}; border-radius:8px;")
        if self._current:
            self.title.setStyleSheet(
                f"color:{palette['accent_text']};font-weight:500;")

    def set_cover(self, pix):
        if pix.isNull():
            return
        from lib.cover import thumb_pixmap
        thumb = thumb_pixmap(pix)
        if thumb is not None:
            self.thumb.setPixmap(thumb)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mouseReleaseEvent(event)


