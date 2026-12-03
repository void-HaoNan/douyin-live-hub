"""对话记录组件：控制台里内嵌用 ChatLogView，独立悬浮窗用 ChatWindow。

数据来源是 data/chat_log.jsonl（适配器写：主播说的、大肥鱼回的）。
"""

from __future__ import annotations

import json
import os
import sys
import time

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QFont, QFontMetrics, QPainter, QPen, QTextCursor
from PySide6.QtWidgets import QApplication, QFrame, QTextEdit, QWidget

try:
    from lib import float_style
except Exception:  # 单独跑这个文件时也能用（cwd 不在 douyin-live 的极端情况）
    import sys as _sys

    _sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from lib import float_style

try:
    from lib import theme as theme_store
except Exception:  # noqa: BLE001 - 单独跑时没有 lib 就退回旧的文件读取
    theme_store = None

try:
    from lib import apppaths
except ImportError:  # 单独跑（没有 lib 在路径上）时退回脚本目录
    apppaths = None

try:
    from lib.logtail import read_chunk as read_log_chunk
except ImportError:  # 单独跑这个文件时退回同目录实现
    read_log_chunk = None

HERE = apppaths.app_dir() if apppaths else os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "data", "chat_log.jsonl")


THEME_FILE = theme_store.FILE if theme_store is not None else os.path.join(HERE, "data", "theme.json")


def read_theme() -> dict:
    """主题唯一入口：能 import lib.theme 就用它，别再自己读一份。"""
    if theme_store is not None:
        try:
            return dict(theme_store.values())
        except Exception:  # noqa: BLE001, S110 - 读不到主题就退回本地 JSON
            pass
    try:
        with open(THEME_FILE, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except Exception:  # noqa: BLE001 - 主题文件缺失/损坏返回空字典
        return {}


def theme_tokens(mode: str | None = None) -> dict:
    """对话预览的语义令牌；导入失败时给一份等价的亮色兜底。"""
    try:
        from console_shell import tokens

        return tokens(mode)
    except Exception:  # noqa: BLE001 - 控制台模块不可用时用兜底色
        return {
            "window": "#f5f5f7", "card": "#ffffff", "text": "#1d1d1f",
            "muted": "#6e6e73", "faint": "#86868b", "border": "#e5e5ea",
            "accent": "#0071e3", "accent_on": "#ffffff",
            "accent_text": "#0071e3", "accent_tint": "#e5f1fb",
            "popup": "#ffffff", "popup_text": "#1d1d1f",
            "popup_border": "#e2e2e8", "popup_hover": "#f2f2f7",
            "disabled": "#86868b", "scroll": "#d8d8de", "scroll_hover": "#bcbcc2",
            "danger": "#c1121f",
        }


def theme_signature() -> tuple:
    try:
        return tuple(theme_store.signature())
    except Exception:  # noqa: BLE001 - 主题模块不可用时按“没变化”处理
        return ()


def resolved_appearance() -> str:
    try:
        return str(theme_store.resolve(theme_store.appearance()))
    except Exception:  # noqa: BLE001 - 主题模块不可用时按亮面
        return "light"


def float_appearance() -> str:
    return resolved_appearance()


def float_palette(mode: str) -> dict:
    """悬浮窗色板：新接口带 appearance，旧接口退回只有 mode。"""
    appearance = float_appearance()
    try:
        return dict(float_style.palette(mode, appearance))
    except TypeError:
        return dict(float_style.palette(mode))


def float_is_dark(mode: str) -> bool:
    appearance = float_appearance()
    try:
        return bool(float_style.is_dark(mode, appearance))
    except TypeError:
        return bool(float_style.is_dark(mode))


def float_card_bg(mode: str) -> tuple:
    appearance = float_appearance()
    try:
        return tuple(float_style.card_bg_rgba(mode, appearance))
    except TypeError:
        return tuple(float_style.card_bg_rgba(mode))


STYLE = """
QWidget { background: transparent; color: #1d1d1f;
          font-family: "Alibaba PuHuiTi"; font-size: 11pt; }
QFrame#floatCard { background: #ffffff; border: 1px solid #ebebef; border-radius: 16px; }
QLabel#floatTitle { color: #1d1d1f; font-size: 14pt; font-weight: 400; }
QLabel#floatHint { color: #9a9aa0; font-size: 10.5pt; }
QFrame#floatLine { background: #f0f0f3; border: none; }
QLabel#floatSize { background: #f0f0f3; border: none; border-radius: 12px;
                   color: #6e6e73; font-size: 9pt; }
QPushButton#floatStep { background: #f0f0f3; border: none; border-radius: 12px;
                        color: #6e6e73; font-size: 9pt; }
QPushButton#floatStep:hover { background: #e8e8ed; color: #1d1d1f; }
QPushButton#floatClose { background: #f0f0f3; border: none; border-radius: 12px;
                         color: #6e6e73; font-size: 13pt; }
QPushButton#floatClose:hover { background: #e8e8ed; color: #1d1d1f; }
QPushButton#floatClose:pressed { background: #dedee4; }
"""


def family_name() -> str:
    """界面上真正用的字体族：主题里改字体立即生效，没设置才退回普惠体。"""
    if theme_store is not None:
        try:
            name = str(theme_store.font_name() or "")
            if name:
                return name
        except Exception:  # noqa: BLE001, S110 - 拿不到主题字体就退回系统字体
            pass
    try:
        import fonts
        return fonts.install()
    except Exception:
        return "Alibaba PuHuiTi"


ICON_DIR = os.path.join(apppaths.res_dir() if apppaths else HERE, "assets", "icons")


def platform_icon(platform: str, size: int = 16, color: str = "#1d1d1f"):
    """平台小图标：B站小电视 / 抖音音符，直接从 assets/icons 渲染并染色。"""
    name = "bilibili" if str(platform).lower() == "bilibili" else "douyin"
    try:
        from console_icons import svg_icon

        return svg_icon(name, color, size)
    except Exception:
        from PySide6.QtGui import QIcon

        return QIcon()


def platform_allows(item: dict, platform: str) -> bool:
    """这条记录要显示在当前平台栏里吗？

    platform 为空表示不筛（单平台模式）；条目里没有 platform 的是 2026-11-07 之前
    的历史记录（当时适配器没打标），一律放行——旧代码把它当抖音，切 B站 时整窗空白。
    """
    if not platform:
        return True
    item_platform = str(item.get("platform") or "").strip().lower()
    return not item_platform or item_platform == str(platform).strip().lower()


def _relative_time(ts: float, now: float | None = None) -> str:
    """把时间戳变成「刚刚 / 12 秒前 / 3 分钟前 / 2 小时前 / 昨天」。"""
    import time as _t

    try:
        value = float(ts)
    except (TypeError, ValueError):
        return ""
    if value <= 0:
        return ""
    now = _t.time() if now is None else now
    diff = max(0, int(now - value))
    if diff < 5:
        return "刚刚"
    if diff < 60:
        return f"{diff} 秒前"
    if diff < 3600:
        return f"{diff // 60} 分钟前"
    if diff < 86400:
        return f"{diff // 3600} 小时前"
    days = diff // 86400
    return "昨天" if days == 1 else f"{days} 天前"


def _stamp_with_relative(ts: float) -> str:
    """18:24（3 分钟前）。"""
    import time as _t

    stamp = _t.strftime("%H:%M", _t.localtime(ts))
    rel = _relative_time(ts)
    return f"{stamp}（{rel}）" if rel else stamp


class ChatLogView(QTextEdit):
    """只读的对话流水，自动跟着文件长；按 channel 分开显示（mic=主播，live=观众）。"""

    def __init__(self, compact: bool = False, channel: str = "mic", platform: str = ""):
        super().__init__()
        self.setReadOnly(True)
        self.compact = compact
        self.channel = channel
        self.platform = platform
        self.platform = platform      # "" 表示不筛平台；douyin / bilibili 只显示那一路
        self.setFrameShape(QFrame.NoFrame)
        self._offset = 0
        self._lines = 0
        self._last_minute = None
        self._placeholder = True
        self._theme_sig = None
        self._colors = theme_tokens()
        self._items = []          # 已解析的对话（最多保留 MAX_ITEMS 条），换字号时直接重绘，不再重读整份日志
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(2)
        self._padded = False
        self._snapping = False
        self.dark = False         # 悬浮窗透明/绿幕/黑幕时置 True：文字换浅色
        self._theme_dark = False  # 主题本身是暗面：内嵌预览也要浅色字
        self.font_pt = None       # 悬浮窗字号（None = 跟主题的记事本字号）
        self.scale_factor = 1.0   # 悬浮窗缩放系数，ChatWindow 按窗口大小实时驱动；内嵌预览恒 1.0
        # 拖动时不吸附（否则会跟手打架），松手/滚轮停下再对齐到整行
        self.verticalScrollBar().sliderReleased.connect(self._snap_top)
        self._apply_theme()
        self._tail()
        self._show_placeholder()
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tail)
        self.timer.start(400)

    MAX_ITEMS = 140          # 预览只保留最近 140 条，避免几千行重排

    def _decorate_menu(self, menu):
        """右键菜单统一成令牌底色、圆角、无阴影。"""
        if menu is None:
            return menu
        try:
            palette = theme_tokens()
            menu.setAttribute(Qt.WA_TranslucentBackground, False)
            menu.setAttribute(Qt.WA_StyledBackground, True)
            menu.setWindowFlag(Qt.NoDropShadowWindowHint, True)
            menu.setStyleSheet(
                f'QMenu{{background:{palette["popup"]};color:{palette["popup_text"]};'
                f'border:1px solid {palette["popup_border"]};border-radius:8px;padding:6px;}}'
                "QMenu::item{background:transparent;padding:5px 20px 5px 14px;border-radius:5px;}"
                f'QMenu::item:selected{{background:{palette["accent_tint"]};'
                f'color:{palette["text"]};}}'
                f'QMenu::separator{{height:1px;background:{palette["border"]};'
                "margin:4px 8px;}")
            # Qt 自带的菜单项是英文，这里换成中文（保留快捷键）
            labels = {"&Copy": "复制", "Copy": "复制", "Select All": "全选",
                      "&Select All": "全选"}
            for action in menu.actions():
                text = str(action.text())
                base, _, shortcut = text.partition("\t")
                if base in labels:
                    action.setText(labels[base] + (("\t" + shortcut) if shortcut else ""))
        except Exception:
            pass
        return menu

    def createStandardContextMenu(self, position=None):
        """Qt 有「无参」和「带坐标」两个重载，两个都要接住，否则 C++ 走自己的默认菜单。"""
        try:
            menu = (super().createStandardContextMenu(position)
                    if position is not None else super().createStandardContextMenu())
        except Exception:
            menu = super().createStandardContextMenu()
        return self._decorate_menu(menu)

    def contextMenuEvent(self, event):
        """右键事件自己接管，确保弹出的一定是上面这份令牌菜单。"""
        try:
            menu = self._decorate_menu(super().createStandardContextMenu(event.pos()))
            menu.exec(event.globalPos())
            menu.deleteLater()
        except Exception:
            super().contextMenuEvent(event)

    def _apply_theme(self) -> None:
        data = read_theme()
        palette = theme_tokens()
        sig = (theme_signature(), data.get("accent"), data.get("chat_font"),
               data.get("card_alpha"), self.dark, self.font_pt)
        if sig == self._theme_sig:
            return False
        self._theme_sig = sig
        self._colors = palette
        self._theme_dark = (str(palette.get("mode") or "") == "dark"
                            or QColor(palette.get("window") or palette.get("card")).lightness() < 128)
        self.accent = str(palette.get("accent_text") or palette.get("accent")
                          or data.get("accent") or "#0071e3")
        # 悬浮窗字号优先用控制台给的 float_style.font_size，没给才跟记事本字号。
        # 这里存的是「基准字号」；悬浮窗（compact=False）按窗口大小再缩放。
        self._base_font = float(self.font_pt or data.get("chat_font") or 18)
        self.font_size = self._base_font
        # 文档边距归零：左右只留 6px，文字贴左；底部不留白，贴底时最后一行本来就完整
        self.document().setDocumentMargin(0)
        handle = palette["scroll"]
        handle_hover = palette["scroll_hover"]
        self.setStyleSheet(
            'QTextEdit { background:transparent; border:none; padding:0 6px 0 6px;'
            ' font-family:"%s"; color:%s; }' % (family_name(), palette["text"])
            + "QScrollBar:vertical { background:transparent; width:8px; margin:0; }"
            f"QScrollBar::handle:vertical {{ background:{handle}; border-radius:4px; min-height:32px; }}"
            f"QScrollBar::handle:vertical:hover {{ background:{handle_hover}; }}"
            "QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height:0; }"
            "QScrollBar::add-page, QScrollBar::sub-page { background:transparent; }"
        )
        self._render()
        return True

    def _font_now(self) -> float:
        """当前该用的字号：基准字号 × 缩放系数。

        scale_factor 由外层 ChatWindow 按「窗口大小 / 300×360」驱动；
        内嵌预览（compact）没有 ChatWindow 设它，恒为 1.0，不缩放。
        """
        base = getattr(self, "_base_font", None) or self.font_size
        scale = float(getattr(self, "scale_factor", 1.0) or 1.0)
        return base * scale

    def _render(self) -> None:
        """用内存里的对话重绘（换字号/切主题走这条路，不重读日志、不重排几千行）。"""
        self.clear()
        self._lines = 0
        self._last_minute = None
        for role, text, ts in self._items:
            self._append(role, text, ts)
        self._anchor_bottom()

    def _tail(self) -> None:
        if self._apply_theme():
            pass
        try:
            size = os.path.getsize(LOG)
        except OSError:
            return
        if size < self._offset:
            self._offset = 0
        if size == self._offset:
            return
        chunk, self._offset = read_log_chunk(LOG, self._offset)
        if not chunk:
            return
        parsed = []
        for line in chunk.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            channel = item.get("channel") or ("mic" if item.get("role") == "主播" else "live")
            if channel != self.channel:
                continue
            if not platform_allows(item, self.platform):
                continue
            role = str(item.get("role", "?"))
            content = str(item.get("text", "")).strip()
            if not content:
                continue                      # 空内容不显示
            if parsed and parsed[-1][0] == role and parsed[-1][1] == content:
                continue                      # 连续重复（历史日志里的双写）只留一条
            parsed.append((role, content, float(item.get("ts") or time.time())))
        if not parsed:
            return
        self._items.extend(parsed)
        if len(self._items) > self.MAX_ITEMS:
            self._items = self._items[-self.MAX_ITEMS:]
            self._render()
        else:
            for role, text, ts in parsed:
                self._append(role, text, ts)

    def set_platform(self, platform: str) -> None:
        """切换显示哪个平台的消息：清空内存并从头读一遍日志。"""
        platform = str(platform or "")
        if platform == self.platform:
            return
        self.platform = platform
        self._items = []
        self.clear()
        self._offset = 0
        self._placeholder = True
        self._show_placeholder()
        self._tail()

    def wheelEvent(self, event) -> None:
        super().wheelEvent(event)
        QTimer.singleShot(70, self._snap_top)

    def _dark_mode(self) -> bool:
        return bool(self.dark or getattr(self, "_theme_dark", False))

    def _show_placeholder(self) -> None:
        """没有对话时给一句浅色提示，卡片不会看起来像坏了。"""
        if self._lines:
            return
        from PySide6.QtGui import QTextCharFormat
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        palette = getattr(self, "_colors", None) or theme_tokens()
        dark = self._dark_mode()
        fmt = QTextCharFormat()
        color = QColor(palette["muted"])
        if dark:
            color.setAlpha(190)
        fmt.setForeground(color)
        if dark:
            fmt.setTextOutline(QPen(QColor(0, 0, 0, 90), 1))
        base = self._font_now()
        fmt.setFontPointSize(max(9.0, base * 0.72))
        cursor.insertText("还没有语音对话" if self.channel == "mic" else "还没有观众消息", fmt)
        self.setTextCursor(cursor)

    def _pad_bottom(self) -> None:
        """文档末尾留一行空白：贴底时最后一行不会被卡片边框切掉。"""
        from PySide6.QtGui import QTextBlockFormat
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)
        fmt = QTextBlockFormat()
        fmt.setLineHeight(max(8.0, self.font_size * 1.25), QTextBlockFormat.LineHeightTypes.FixedHeight)
        cursor.insertBlock(fmt)

    def _snap_top(self) -> None:
        """把滚动位置对齐到某条消息的顶部，顶边永远不出现半截字。"""
        bar = self.verticalScrollBar()
        value = bar.value()
        # 贴底一律不吸附：新消息必须完整露在底部；吸附会把最后一行顶出视口
        if value <= 0 or value >= bar.maximum() - 2:
            return
        doc = self.document()
        layout = doc.documentLayout()
        best = 0
        block = doc.firstBlock()
        while block.isValid():
            top = int(layout.blockBoundingRect(block).top())
            if top > value:
                break
            best = max(best, top)
            # 块内每一行的起点也当候选：吸附步长最多一行，底部留白足够，
            # 贴底时最后一行不会被顶出可视区。
            bl = block.layout()
            if bl is not None:
                for i in range(bl.lineCount()):
                    line_top = top + int(bl.lineAt(i).y())
                    if line_top <= value:
                        best = max(best, line_top)
            block = block.next()
        if best != value:
            bar.setValue(min(best, bar.maximum()))

    def _anchor_bottom(self) -> None:
        self.verticalScrollBar().setValue(self.verticalScrollBar().maximum())
        self._snap_top()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self._anchor_bottom)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        QTimer.singleShot(0, self._anchor_bottom)

    def _append(self, role: str, text: str, ts: float) -> None:
        """像 QQ 一样：时间居中做分隔，同一分钟内不重复标时间。"""
        from PySide6.QtGui import QTextBlockFormat
        is_pet = role == "大肥鱼"
        palette = getattr(self, "_colors", None) or theme_tokens()
        dark = self._dark_mode()
        accent = palette.get("accent_text") or getattr(self, "accent", "#0071e3")
        name_color = QColor(accent) if is_pet else QColor(palette["text"])
        body_color = QColor(palette["text"])
        time_color = QColor(palette["muted"])
        size = self._font_now()   # 悬浮窗随窗口缩放，内嵌预览恒定基准值
        time_size = max(7.0, size * 0.5)

        def mark(color, point=None, bold=False):
            """描一圈极淡的黑边，让白字压在亮画面上还认得出。

            2026-11-03 两次改动后的定稿：
            - 最早用 alpha 200 的实心描边，字被撑胖发糊；
            - 后来改成 QGraphicsDropShadowEffect 挂控件，结果透明窗口 + 特效 + 定时刷新
              会出残影、拖动重绘冻结（用户反馈「大小调不了、偶尔消失残留一块」）；
            - 现在退回逐字描边，但把 alpha 压到 90，既不太糊、也不会有特效残影。
            """
            fmt = _fmt(color, size if point is None else point, bold)
            if dark:
                fmt.setTextOutline(QPen(QColor(0, 0, 0, 90), 1))
            return fmt

        if getattr(self, "_placeholder", True) and self._lines == 0:
            self._placeholder = False
            self.clear()
            self._last_minute = None
        cursor = self.textCursor()
        cursor.movePosition(QTextCursor.End)

        stamp = time.strftime("%H:%M", time.localtime(ts))
        display_stamp = _stamp_with_relative(ts)
        if stamp != getattr(self, "_last_minute", None):
            self._last_minute = stamp
            divider = QTextBlockFormat()
            divider.setAlignment(Qt.AlignHCenter)
            divider.setTopMargin(10 if self._lines else 2)
            divider.setBottomMargin(6)
            cursor.insertBlock(divider)
            cursor.insertText(display_stamp, mark(time_color, time_size))

        block = QTextBlockFormat()
        block.setTopMargin(4)
        block.setBottomMargin(4)
        cursor.insertBlock(block)
        # 统一排版（和「大肥鱼和观众」一致）：昵称一行，正文另起一行铺满整行。
        # 不再按名字长短分支——名字长不长都这么排（2026-11-08 用户要求）。
        name_text = _short_name(role)
        cursor.insertText(name_text, mark(name_color, bold=True))
        cursor.insertText("：", mark(body_color))
        gap = QTextBlockFormat()
        gap.setTopMargin(1)
        gap.setBottomMargin(4)
        cursor.insertBlock(gap)
        cursor.insertText(text, mark(body_color))

        self.setTextCursor(cursor)
        self.ensureCursorVisible()
        bar = self.verticalScrollBar()
        if bar.maximum() - bar.value() < 48:
            self._anchor_bottom()
        self._lines += 1
        if self._lines > 300:
            self.clear()
            self._lines = 0
            self._last_minute = None


def _short_name(name: str, max_width: int = 12) -> str:
    """昵称太长会把正文挤成一列（一行一个字），按显示宽度截成一小段。

    2026-11-07 用户反馈：昵称「大肥鱼～小鲸鱼🐳」时消息被挤成竖排。
    宽度按东亚宽字（中文/emoji）算 2、普通字符算 1，超过 12 就截断加省略号。
    """
    import unicodedata

    text = str(name or "").strip()
    width = 0
    kept = []
    for char in text:
        char_width = 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if width + char_width > max_width:
            kept.append("…")
            break
        width += char_width
        kept.append(char)
    return "".join(kept)


def _fmt(color, size, bold=False):
    from PySide6.QtGui import QFont, QTextCharFormat
    fmt = QTextCharFormat()
    fmt.setForeground(color)
    fmt.setFontPointSize(float(size))
    if bold:
        fmt.setFontWeight(QFont.Medium)
    return fmt


# 当前开着的对话悬浮窗实例：两窗互相磁吸，拖到对方边缘自动拼成一列/一行
_OPEN_FLOATS = []
SNAP_PX = 16


class ChatWindow(QWidget):
    """记事本式悬浮窗：跟播放器悬浮同一套做法。

    - 纯 QPainter 自绘，没有子控件，OBS / 直播伴侣能直接「窗口采集」；
    - 字体用 QFont 点号 + 随窗口缩放，暗色/透明底用「偏移 1px 阴影」而非描边——
      这是播放器歌名读性好的关键；
    - 窗口边缘抓边缩放，跨屏 DPI 钉回用户想要的逻辑尺寸。
    """

    TITLES = {"mic": "我和大肥鱼", "live": "大肥鱼和观众"}
    BASE_W, BASE_H = 300, 360
    # 边只要最外 3px（不误触），角给 12px 好抓斜角缩放；按钮区在 _edges_at 里整体排除。
    EDGE, CORNER = 3, 12
    MAX_ITEMS = 160

    def __init__(self, channel: str = "mic", on_close=None, platform: str = ""):
        super().__init__()
        self.channel = channel
        self.platform = platform
        self.on_close = on_close
        self._drag = None
        self._resize_edges = Qt.Edges()
        self._resize_start = None
        self._style_mtime = None
        self._items = []
        self._offset = 0
        self._scroll_px = 0       # 像素滚动偏移，0=贴最新；往上滚增大翻历史
        self._font_pt = None
        self._base_font = 16
        self._fixing_size = False
        self._want_size = QSize(self.BASE_W, self.BASE_H)
        self._theme_sig = None
        self._close_rect = QRect()
        self._unlink_rect = QRect()
        self._close_hover = False     # 叉默认隐藏，鼠标悬停到右上角才显示
        self._close_btn_hover = False # 单独悬停在叉本身时才是红底（不是整块控件区）
        self._close_press = False
        self._link = None             # 吸附成组后指向另一个窗；组内拖动/缩放联动
        self._link_offset = QPoint()  # 按下时记下的两窗相对偏移，组内同移用
        self._pinned = True           # 置顶开关，默认置顶（保持旧行为）
        self._pin_rect = QRect()
        self.setMouseTracking(True)
        self.setWindowTitle(self.TITLES.get(channel, "对话记录"))
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMinimumSize(240, 240)
        self.resize(self.BASE_W, self.BASE_H)
        self._mode = float_style.read()
        self._font_pt = float_style.read_font()
        self._apply_base_font()
        self._restore_geometry()

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._read_log)
        self._timer.start(400)
        self._style_timer = QTimer(self)
        self._style_timer.setInterval(800)
        self._style_timer.timeout.connect(self._watch_float_style)
        self._style_timer.start()
        self._read_log()
        if self not in _OPEN_FLOATS:
            _OPEN_FLOATS.append(self)
        # 置顶按保存的状态应用（和控制台同一套 SetWindowPos 逻辑）
        try:
            from lib import win_top
            win_top.set_topmost(self, self._pinned)
        except Exception:
            pass

    # ---------- 字号 ----------
    def _scale(self) -> float:
        return max(0.7, min(1.8, min(self.width() / self.BASE_W,
                                     self.height() / self.BASE_H)))

    def _apply_base_font(self) -> None:
        try:
            from lib.theme import chat_font
            self._base_font = float(self._font_pt or chat_font() or 16)
        except Exception:
            self._base_font = float(self._font_pt or 16)

    def _refresh_theme(self) -> bool:
        """主题/字体/悬浮样式变化：原地更新字号与图标缓存，不重建窗口。"""
        signature = theme_signature()
        changed = signature != self._theme_sig
        self._theme_sig = signature
        self._apply_base_font()
        self._icon_cache_key = None
        if changed:
            self.update()
        return changed

    def _font(self, size: float, bold: bool = False) -> QFont:
        # 三个因子都要乘：用户 A-/A+ 调的基准（_base_font，默认 16）、窗口缩放、传入的相对字号。
        # 2026-11-03 漏了基准因子，导致控制台 A+/A- 按了没反应（审美规范 §24 硬依赖）。
        k = (self._base_font or 16) / 16.0
        pt = size * k * self._scale()
        f = QFont(family_name(), max(10, int(round(pt))))
        f.setBold(bold)
        return f

    def _accent(self) -> QColor:
        try:
            from lib.theme import accent
            return QColor(str(accent()))
        except Exception:
            return QColor("#39c5bb")

    def set_platform(self, platform: str) -> None:
        """切换平台：左上角图标跟着换，内容也按新平台重读一遍。

        以前这里只换图标不重读，设置里切到 B站，悬浮窗还挂着抖音那批消息。
        """
        platform = str(platform or "")
        if platform == self.platform:
            return
        self.platform = platform
        self._icon_cache_key = None
        self._items = []
        self._offset = 0
        self._read_log()
        self.update()

    def _platform_pix(self, px: int, dark: bool):
        """左上角平台小图标：B站小电视 / 抖音音符，按当前模式换色并缓存。"""
        key = (self.platform, dark, px)
        if getattr(self, "_icon_cache_key", None) != key:
            self._icon_cache_key = key
            if dark:
                color = "#ffffff"
            else:
                color = QColor(*float_palette(self._mode)["fg"]).name()
            self._icon_pix = platform_icon(self.platform, px, color).pixmap(px, px)
        return self._icon_pix

    # ---------- 数据 ----------
    def nativeEvent(self, event_type, message):
        """收到「主题变了」广播立刻重画（不用等下一轮对话或 400ms 轮询）。"""
        try:
            from lib import theme_bus

            if theme_bus.is_theme_message(message):
                self._refresh_theme()
                self.update()
                return True, 0
        except Exception:  # noqa: BLE001 - 广播处理失败不影响正常事件
            pass
        return super().nativeEvent(event_type, message)

    def _read_log(self) -> None:
        # 主题色/字体可能被别处改（跟随封面换色、控制台主题面板）：按指纹原地刷新。
        # 以前只在「读到新对话」之后才 update，所以颜色要等下一轮对话才变
        # （2026-11-10 用户反馈「悬浮窗得对话一轮才变色」）。
        try:
            self._refresh_theme()
            accent = self._accent().name()
        except Exception:  # noqa: BLE001 - 取色失败就按原来的画
            accent = ""
        if accent and accent != getattr(self, "_last_accent", None):
            self._last_accent = accent
            self.update()
        try:
            size = os.path.getsize(LOG)
        except OSError:
            return
        if size < self._offset:
            self._offset = 0
            self._items = []
        if size == self._offset:
            return
        chunk, self._offset = read_log_chunk(LOG, self._offset)
        if not chunk:
            return
        parsed = []
        for line in chunk.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                item = json.loads(line)
            except json.JSONDecodeError:
                continue
            ch = item.get("channel") or ("mic" if item.get("role") == "主播" else "live")
            if ch != self.channel:
                continue
            # 没写 platform 的是历史记录，一律放行；只有显式写了别的平台才过滤。
            if not platform_allows(item, self.platform):
                continue
            parsed.append((item.get("role", "?"), str(item.get("text", "")),
                           float(item.get("ts") or time.time())))
        if not parsed:
            return
        self._items.extend(parsed)
        if len(self._items) > self.MAX_ITEMS:
            self._items = self._items[-self.MAX_ITEMS:]
        self.update()

    def _watch_float_style(self) -> None:
        self._refresh_theme()
        try:
            mtime = os.path.getmtime(float_style.FILE)
        except OSError:
            return
        if mtime == self._style_mtime:
            return
        self._style_mtime = mtime
        mode = float_style.read()
        font = float_style.read_font()
        if mode != self._mode or font != self._font_pt:
            self._mode = mode
            self._font_pt = font
            self._apply_base_font()
        self.update()   # 透明度等任何 float_style 变化都重绘，别只认模式/字号

    # ---------- 几何 ----------
    def _pos_file(self) -> str:
        return os.path.join(HERE, "data", "chat_float_%s.json" % self.channel)

    def _restore_geometry(self) -> None:
        try:
            with open(self._pos_file(), "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            self._pinned = bool(data.get("pinned", True))
        except Exception:
            return
        try:
            screen = QApplication.screenAt(QPoint(int(data.get("x") or 0), int(data.get("y") or 0)))
            screen = screen or QApplication.primaryScreen()
            area = screen.availableGeometry()
            width = int(data.get("w") or 0) or self.width()
            height = int(data.get("h") or 0) or self.height()
            width = max(self.minimumWidth(), min(width, area.width()))
            height = max(self.minimumHeight(), min(height, area.height()))
            self.resize(width, height)
            self._want_size = QSize(width, height)
            x = max(area.left(), min(int(data.get("x") or 0), area.right() - width + 1))
            y = max(area.top(), min(int(data.get("y") or 0), area.bottom() - height + 1))
            self.move(x, y)
        except Exception:
            pass

    def _save_geometry(self) -> None:
        try:
            os.makedirs(os.path.dirname(self._pos_file()), exist_ok=True)
            geo = self.geometry()
            with open(self._pos_file(), "w", encoding="utf-8") as handle:
                json.dump({"x": geo.x(), "y": geo.y(), "w": geo.width(), "h": geo.height(),
                           "pinned": bool(self._pinned)}, handle)
        except Exception:
            pass

    def showEvent(self, event):
        super().showEvent(event)
        # 恢复的位置可能落在屏幕外（换过显示器/分辨率），显示时夹回可见区，
        # 否则一半在屏幕外，右上角的置顶和关闭按钮就跟着看不见了。
        try:
            geo = self.frameGeometry()
            screen = QApplication.screenAt(geo.center()) or QApplication.primaryScreen()
            area = screen.availableGeometry()
            x = min(max(area.left(), geo.x()), area.right() - geo.width() + 1)
            y = min(max(area.top(), geo.y()), area.bottom() - geo.height() + 1)
            if (x, y) != (geo.x(), geo.y()):
                self.move(x, y)
        except Exception:
            pass

    def moveEvent(self, event):
        super().moveEvent(event)
        self._save_geometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._save_geometry()
        self.update()
        if self._fixing_size or self._want_size is None:
            return
        if self.size() != self._want_size:
            self._snap_to_want_size()

    def event(self, event):
        if event.type() in (QEvent.Type.ScreenChangeInternal, QEvent.Type.DevicePixelRatioChange):
            QTimer.singleShot(0, self._snap_to_want_size)
        return super().event(event)

    def _snap_to_want_size(self) -> None:
        want = getattr(self, "_want_size", None)
        if self._fixing_size or not want or self.size() == want:
            return
        self._fixing_size = True
        try:
            self.resize(want)
        finally:
            self._fixing_size = False
        self._save_geometry()

    def _snap_to_siblings(self, x: int, y: int):
        """拖到另一个对话悬浮窗边缘时磁吸对齐，拼成一列或一行。

        上下拼：本窗底贴对方顶 / 本窗顶贴对方底，同时把 x 对齐到对方，成一列；
        左右拼：本窗右贴对方左 / 本窗左贴对方右，同时把 y 对齐到对方，成一行。
        """
        w, h = self.width(), self.height()
        best = None
        for other in _OPEN_FLOATS:
            if other is self or not other.isVisible():
                continue
            if other in getattr(self, "_no_snap", ()):
                continue
            if other is self._link:
                continue   # 已成组的不参与磁吸（组内靠联动，不靠吸）
            og = other.geometry()
            h_overlap = not (x + w < og.left() or x > og.right())
            v_overlap = not (y + h < og.top() or y > og.bottom())
            cands = []
            if h_overlap:
                cands.append((abs((y + h) - og.top()), og.x(), og.top() - h))   # 我在他上面
                cands.append((abs(y - og.bottom()), og.x(), og.bottom()))       # 我在他下面
            if v_overlap:
                cands.append((abs((x + w) - og.left()), og.left() - w, og.y()))  # 我在他左边
                cands.append((abs(x - og.right()), og.right(), og.y()))          # 我在他右边
            for dist, nx, ny in cands:
                if dist <= SNAP_PX and (best is None or dist < best[0]):
                    best = (dist, nx, ny)
        if best is None:
            return x, y
        return best[1], best[2]

    def _ctrl_zone(self) -> QRect:
        """右上角控件区：把实际显示的按钮连成一片，悬停进这块才显示按钮。

        未成组时只有「置顶+关闭」两个按钮，不预留中间的解除位，避免两者间距拉太开。
        """
        s = self._scale()
        cw = int(20 * s)
        gap = int(6 * s)
        count = 3 if self._link is not None else 2
        width = cw * count + gap * (count - 1)
        return QRect(self.width() - int(14 * s) - width, int(7 * s), width, cw)

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        try:
            from lib import win_top
            win_top.set_topmost(self, self._pinned)
        except Exception:
            pass
        self._save_geometry()
        self.update()

    def _link_with(self, other) -> None:
        """和另一个窗成组：之后拖动同移、缩放同步、尺寸拉齐。"""
        if other is self or other is None:
            return
        self._link = other
        other._link = self
        other._want_size = QSize(self.width(), self.height())
        other.resize(self.width(), self.height())   # 成组即同步宽高
        self._restack(other)
        self.update()
        other.update()

    def _unlink(self) -> None:
        other = self._link
        self._link = None
        self._unlink_rect = QRect()
        if other is not None:
            other._link = None
            other._unlink_rect = QRect()
            other.update()
        self.update()

    def _restack(self, other) -> None:
        """把 other 摆到和 self 贴齐的位置，保持原来的相对方位（上/下/左/右）。"""
        g, og = self.geometry(), other.geometry()
        dx = og.center().x() - g.center().x()
        dy = og.center().y() - g.center().y()
        if abs(dx) <= abs(dy):
            other.move(g.x(), g.bottom() + 1 if dy >= 0 else g.top() - other.height())
        else:
            other.move(g.right() + 1 if dx >= 0 else g.left() - other.width(), g.y())

    # ---------- 交互 ----------
    def _edges_at(self, pos: QPoint) -> Qt.Edges:
        # 右上角按钮区（置顶/解除/关闭）不算缩放边，否则悬停按钮先变缩放光标、点按钮像拖窗
        if self._ctrl_zone().contains(pos):
            return Qt.Edges()
        edges = Qt.Edges()
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        if x <= self.EDGE:
            edges |= Qt.LeftEdge
        if x >= w - self.EDGE:
            edges |= Qt.RightEdge
        if y <= self.EDGE:
            edges |= Qt.TopEdge
        if y >= h - self.EDGE:
            edges |= Qt.BottomEdge
        if x <= self.CORNER and y <= self.CORNER:
            edges |= Qt.LeftEdge | Qt.TopEdge
        if x >= w - self.CORNER and y <= self.CORNER:
            edges |= Qt.RightEdge | Qt.TopEdge
        if x <= self.CORNER and y >= h - self.CORNER:
            edges |= Qt.LeftEdge | Qt.BottomEdge
        if x >= w - self.CORNER and y >= h - self.CORNER:
            edges |= Qt.RightEdge | Qt.BottomEdge
        return edges

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if self._close_rect.isValid() and self._close_rect.contains(pos):
                self._close_press = True   # 按下先给_pressed 红，松手才真关
                self.update()
                return
            if self._unlink_rect.isValid() and self._unlink_rect.contains(pos):
                self._unlink()             # 解除联动
                self.update()
                return
            if self._pin_rect.isValid() and self._pin_rect.contains(pos):
                self._toggle_pin()         # 置顶开关
                return
            edges = self._edges_at(pos)
            if edges != Qt.Edges():
                self._resize_edges = edges
                self._resize_start = (event.globalPosition().toPoint(), QRect(self.geometry()))
                return
            self._drag = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            if self._link is not None and self._link.isVisible():
                self._link_offset = self._link.pos() - self.pos()
            # 已经和某个窗贴在一起的，这次拖动不对它磁吸，否则一拖就被吸回原位（拖不动）
            self._no_snap = set()
            g = self.geometry()
            for other in _OPEN_FLOATS:
                if other is self or not other.isVisible():
                    continue
                og = other.geometry()
                if (abs(g.bottom() + 1 - og.top()) <= 1 or abs(og.bottom() + 1 - g.top()) <= 1
                        or abs(g.right() + 1 - og.left()) <= 1 or abs(og.right() + 1 - g.left()) <= 1):
                    self._no_snap.add(other)
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if self._resize_edges and self._resize_start is not None:
            delta = event.globalPosition().toPoint() - self._resize_start[0]
            rect = QRect(self._resize_start[1])
            minimum = self.minimumSize()
            if self._resize_edges & Qt.LeftEdge:
                rect.setLeft(min(rect.left() + delta.x(), rect.right() - minimum.width()))
            if self._resize_edges & Qt.RightEdge:
                rect.setRight(max(rect.right() + delta.x(), rect.left() + minimum.width()))
            if self._resize_edges & Qt.TopEdge:
                rect.setTop(min(rect.top() + delta.y(), rect.bottom() - minimum.height()))
            if self._resize_edges & Qt.BottomEdge:
                rect.setBottom(max(rect.bottom() + delta.y(), rect.top() + minimum.height()))
            self._want_size = rect.size()
            self.setGeometry(rect)
            if self.size() != self._want_size:
                self._want_size = self.size()
            link = self._link
            if link is not None and link.isVisible():
                # 连 _want_size 一起设，否则对方的跨屏 DPI 守卫会把它钉回旧尺寸
                link._want_size = QSize(self.width(), self.height())
                link.resize(self.width(), self.height())   # 组内宽高同步
                self._restack(link)                        # 保持贴齐
            self.update()
            return
        if self._drag is not None and event.buttons() & Qt.LeftButton:
            # 注意：QPoint - QPoint 返回 QPoint，不能直接解包成 nx, ny（这里曾抛
            # TypeError 导致整个拖动失效，用户反馈「拖不动」）
            target = event.globalPosition().toPoint() - self._drag
            nx, ny = self._snap_to_siblings(target.x(), target.y())
            self.move(nx, ny)
            link = self._link
            if link is not None and link.isVisible():
                link.move(nx + self._link_offset.x(), ny + self._link_offset.y())
            return
        pos = event.position().toPoint()
        over = self._ctrl_zone().contains(pos)
        if over != self._close_hover:
            self._close_hover = over
            self.update()
        btn_hot = self._close_rect.isValid() and self._close_rect.contains(pos)
        if btn_hot != self._close_btn_hover:
            self._close_btn_hover = btn_hot
            self.update()
        if over:
            self.setCursor(Qt.PointingHandCursor)   # 按钮区给手型，不给缩放光标
            return
        edges = self._edges_at(pos)
        if edges == Qt.Edges():
            self.unsetCursor()
        elif (edges & Qt.TopEdge and edges & Qt.LeftEdge) or (edges & Qt.BottomEdge and edges & Qt.RightEdge):
            self.setCursor(Qt.SizeFDiagCursor)
        elif (edges & Qt.TopEdge and edges & Qt.RightEdge) or (edges & Qt.BottomEdge and edges & Qt.LeftEdge):
            self.setCursor(Qt.SizeBDiagCursor)
        elif edges & (Qt.LeftEdge | Qt.RightEdge):
            self.setCursor(Qt.SizeHorCursor)
        else:
            self.setCursor(Qt.SizeVerCursor)
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        was_dragging = self._drag is not None
        if self._close_press:
            self._close_press = False
            if self._close_rect.isValid() and self._close_rect.contains(event.position().toPoint()):
                self.close()
                return
        self._drag = None
        self._resize_edges = Qt.Edges()
        self._resize_start = None
        self._no_snap = set()
        # 松手时若和另一个窗贴齐，成组：之后拖动同移、缩放同步
        if was_dragging and self._link is None:
            g = self.geometry()
            for other in _OPEN_FLOATS:
                if other is self or not other.isVisible():
                    continue
                og = other.geometry()
                if (abs(g.bottom() + 1 - og.top()) <= 1 or abs(og.bottom() + 1 - g.top()) <= 1
                        or abs(g.right() + 1 - og.left()) <= 1 or abs(og.right() + 1 - g.left()) <= 1):
                    self._link_with(other)
                    break
        super().mouseReleaseEvent(event)

    def leaveEvent(self, event):
        if self._close_hover or self._close_btn_hover:
            self._close_hover = False
            self._close_btn_hover = False
            self.update()
        super().leaveEvent(event)

    def wheelEvent(self, event):
        # 滚轮上（delta>0）= 往历史翻（scroll_px 增大）；滚轮下 = 回最新。方向跟常规一致。
        delta = event.angleDelta().y()
        if delta:
            self._scroll_px = max(0, self._scroll_px + delta)
            self.update()
        super().wheelEvent(event)

    def closeEvent(self, event):
        self._save_geometry()
        if self in _OPEN_FLOATS:
            _OPEN_FLOATS.remove(self)
        if self._link is not None:      # 我关了，对方解除联动，别留着悬空引用
            self._link._link = None
            self._link = None
        if callable(self.on_close):
            try:
                self.on_close()
            except Exception:
                pass
        super().closeEvent(event)

    # ---------- 绘制 ----------
    def paintEvent(self, _event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        # 半透明窗口不会自动擦掉上一帧：从黑幕/绿幕切回透明或卡片时，
        # 旧底色会残留在画布上（用户看到的「偶尔一块纯黑」就是这么来的）。
        # 每帧先按 Source 模式把整块画布清成透明，再正常绘制。
        painter.setCompositionMode(QPainter.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.transparent)
        painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
        w, h = self.width(), self.height()
        s = self._scale()
        dark = float_is_dark(self._mode)
        colors = float_palette(self._mode)
        fg = QColor(*colors["fg"])
        meta = QColor(*colors["meta"])
        dim = QColor(*colors["dim"])
        line_c = QColor(*colors["line"])
        theme_palette = theme_tokens()
        try:
            from console_shell import qcolor as css_color
        except Exception:  # noqa: BLE001 - 单独跑时退回 QColor
            css_color = QColor
        fallback_fg = QColor(colors["fg"][0], colors["fg"][1], colors["fg"][2])
        danger = css_color(theme_palette["danger"]) if theme_palette.get("danger") else fallback_fg
        shadow = (css_color(theme_palette["shadow"]) if theme_palette.get("shadow")
                  else QColor(0, 0, 0, 60))
        if theme_palette.get("card"):
            danger_cross = css_color(theme_palette["card"])
        else:
            danger_cross = QColor(colors["card_bg"][0], colors["card_bg"][1],
                                  colors["card_bg"][2])

        # 背景色和播放器悬浮走同一个出口 float_style.card_bg_rgba，
        # 透明度由主题面板的旋钮统一控制，不再各写一套硬编码
        painter.setPen(QPen(QColor(*colors["border"])))
        painter.setBrush(QColor(*float_card_bg(self._mode)))
        painter.drawRoundedRect(QRect(0, 0, w - 1, h - 1), int(16 * s), int(16 * s))
        painter.setBrush(Qt.NoBrush)

        def shadow_text(rect, flags, value, color):
            if dark:
                painter.setPen(QColor(0, 0, 0, 150))
                painter.drawText(rect.translated(1, 1), flags, value)
            painter.setPen(color)
            painter.drawText(rect, flags, value)

        pad = int(14 * s)
        # 左上角平台图标（B站小电视 / 抖音音符），标题跟在后面
        icon_px = int(16 * s)
        pix = self._platform_pix(icon_px, dark)
        ix = pad
        if not pix.isNull():
            painter.drawPixmap(ix, int(9 * s), pix)
            ix += icon_px + int(6 * s)
        painter.setFont(self._font(14, True))
        painter.setPen(fg)
        title = self.TITLES.get(self.channel, "对话记录")
        painter.drawText(QRect(ix, int(6 * s), w - ix - pad - int(26 * s), int(22 * s)),
                         Qt.AlignLeft | Qt.AlignVCenter, title)
        # 右上角隐藏式按钮：关闭× 最右；成组时中间才插入「解除」；置顶图钉在其左。
        # 未成组不预留解除位，否则置顶和关闭之间会空出一大段。
        cw0 = int(20 * s)
        gap0 = int(6 * s)
        # 按钮默认隐藏，鼠标移到右上角才显示（用户要求保持隐藏式）
        show_ctrl = self._close_hover or self._close_press
        close_r = QRect(w - pad - cw0, int(7 * s), cw0, cw0)
        if self._link is not None:
            unlink_r = QRect(close_r.left() - gap0 - cw0, int(7 * s), cw0, cw0)
            pin_r = QRect(unlink_r.left() - gap0 - cw0, int(7 * s), cw0, cw0)
            self._unlink_rect = unlink_r
        else:
            unlink_r = QRect()
            pin_r = QRect(close_r.left() - gap0 - cw0, int(7 * s), cw0, cw0)
            self._unlink_rect = QRect()
        self._close_rect = close_r
        self._pin_rect = pin_r
        if show_ctrl:
            # 置顶图钉：和控制台同一个 pushpin 素材；置顶=亮色，取消=灰
            from lib import win_top
            pcol = fg.name() if self._pinned else meta.name()
            ppix = win_top.pin_pixmap(pcol, int(12 * s))
            painter.setPen(Qt.NoPen)
            painter.setBrush(shadow)
            painter.drawEllipse(pin_r)
            painter.setBrush(Qt.NoBrush)
            if not ppix.isNull():
                ir = QRect(pin_r.center().x() - int(6 * s), pin_r.center().y() - int(6 * s),
                           int(12 * s), int(12 * s))
                painter.drawPixmap(ir, ppix)
            # 解除联动：只有成组才画
            if self._link is not None:
                painter.setPen(Qt.NoPen)
                painter.setBrush(shadow)
                painter.drawEllipse(unlink_r)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(meta, 1.4))
                q = int(6 * s)
                painter.drawRect(QRect(unlink_r.center().x() - q - 1, unlink_r.center().y() - q, q, q))
                painter.drawRect(QRect(unlink_r.center().x() + 1, unlink_r.center().y(), q, q))
            # 关闭×：只有鼠标真正压到叉上（或按下）才红底；进控件区只显示、不变红
            if self._close_press:
                bg = danger
            elif self._close_btn_hover:
                bg = danger.lighter(115)
            else:
                bg = shadow
            painter.setPen(Qt.NoPen)
            painter.setBrush(bg)
            painter.drawEllipse(close_r)
            painter.setBrush(Qt.NoBrush)
            # 叉按圆心对称画，内缩和线宽都跟缩放走，否则看起来歪
            # 浮点算圆心：整数取整会让叉叉看起来偏右下
            cx = close_r.x() + close_r.width() / 2.0
            cy = close_r.y() + close_r.height() / 2.0
            half = max(3.0, 3.6 * s)
            closing = self._close_press or self._close_btn_hover
            cross = danger_cross if closing else fg
            pen = QPen(cross, max(1.0, 1.3 * s))
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - half, cy - half), QPointF(cx + half, cy + half))
            painter.drawLine(QPointF(cx + half, cy - half), QPointF(cx - half, cy + half))
        painter.setPen(QPen(line_c))
        painter.drawLine(pad, int(34 * s), w - pad, int(34 * s))

        body_top = int(42 * s)
        body_h = h - body_top - int(10 * s)
        body_font = self._font(15)
        name_font = self._font(15, True)
        time_font = self._font(11)
        fm_b = QFontMetrics(body_font)
        fm_n = QFontMetrics(name_font)
        fm_t = QFontMetrics(time_font)

        if not self._items:
            painter.setFont(body_font)
            painter.setPen(meta)
            painter.drawText(QRect(pad, body_top, w - pad * 2, body_h), Qt.AlignCenter,
                             "还没有语音对话" if self.channel == "mic" else "还没有观众消息")
            painter.end()
            return

        def item_h(role, text, ts, with_divider):
            # 统一排版：昵称一行，正文另起一行铺满整行；量高和绘制用同一宽度，
            # 否则换行行数对不上，滚动会跳
            avail = w - pad * 2
            bh = fm_n.lineSpacing() + fm_b.boundingRect(
                QRect(0, 0, avail, 10000), Qt.TextWordWrap, text).height()
            hh = bh + int(4 * s)
            if with_divider:
                hh += fm_t.lineSpacing() + int(6 * s)
            return hh

        def needs_divider(i):
            if i == 0:
                return True
            return time.strftime("%H:%M", time.localtime(self._items[i][2])) != \
                   time.strftime("%H:%M", time.localtime(self._items[i - 1][2]))

        # 像素级滚动视图：每条消息在内容里的位置是固定的，滚动只移动视口，
        # 顶部露出的半条用裁剪切干净——不再整块重排，就不会抽帧错乱。
        blocks = []
        for i, (role, text, ts) in enumerate(self._items):
            blocks.append((i, item_h(role, text, ts, needs_divider(i)), needs_divider(i)))
        total = sum(bh for _, bh, _ in blocks)
        view = body_h
        painter.setClipRect(QRect(0, body_top, w, view))
        if total <= view:
            y = body_top + (view - total)   # 消息没满一屏：底部对齐
            hidden = 0
        else:
            max_scroll = total - view
            sp = max(0, min(int(self._scroll_px), max_scroll))
            self._scroll_px = sp
            hidden = max_scroll - sp        # 视口上方藏掉的像素
            y = body_top - hidden
        for i, hh, div in blocks:
            if y + hh <= body_top:          # 整条在视口上方，跳过
                y += hh
                continue
            if y >= body_top + view:        # 已到视口下方，停
                break
            role, text, ts = self._items[i]
            if div:
                stamp = _stamp_with_relative(ts)
                painter.setFont(time_font)
                tw = fm_t.horizontalAdvance(stamp)
                cy = y + fm_t.lineSpacing() // 2
                painter.setPen(QPen(line_c))
                painter.drawLine(pad, cy, (w - tw) // 2 - int(6 * s), cy)
                painter.drawLine((w + tw) // 2 + int(6 * s), cy, w - pad, cy)
                # 时间用比正文稍暗但不透明的颜色，并加投影：透明底上才看得清
                stamp_color = meta
                shadow_text(QRect(pad, y, w - pad * 2, fm_t.lineSpacing()),
                            Qt.AlignHCenter, stamp, stamp_color)
                y += fm_t.lineSpacing() + int(6 * s)
            name = role + "："
            name_color = self._accent() if role == "大肥鱼" else fg
            avail = w - pad * 2
            painter.setFont(name_font)
            # 统一排版（和「大肥鱼和观众」一致）：昵称一行，正文另起一行铺满整行；
            # 名字太长只做省略号收尾，不影响正文的排版位置（2026-11-08 用户要求）
            shadow_text(QRect(pad, y, avail, fm_n.lineSpacing()), Qt.AlignLeft,
                        fm_n.elidedText(name, Qt.ElideRight, avail), name_color)
            y += fm_n.lineSpacing()
            body_rect = QRect(pad, y, avail, 10000)
            painter.setFont(body_font)
            shadow_text(body_rect, Qt.TextWordWrap, text, fg)
            y += fm_b.boundingRect(body_rect, Qt.TextWordWrap, text).height() + int(4 * s)
        painter.setClipping(False)
        painter.end()

def main() -> int:
    app = QApplication.instance() or QApplication([])
    try:
        import fonts
        app.setFont(fonts.base_font(10))
    except Exception:
        pass
    channel = "mic"
    for arg in sys.argv[1:]:
        if arg in ("mic", "live"):
            channel = arg
    window = ChatWindow(channel)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
