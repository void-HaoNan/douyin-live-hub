"""直播采集界面：专门给 OBS / 直播伴侣抓的全屏窗口。

三栏排布，手动 `python live_overlay.py` 启动后铺满主屏（控制台没有入口，2026-11-08 核实）：
  左栏  正在放的歌 + 歌词 + 待播歌单
  中栏  大肥鱼舞台（背景可用图片或视频，右键换）
  右栏  直播间对话

其它约定：
  - 无边框、置顶、不进任务栏，靠托盘图标显示/隐藏；
  - 右键切背景：玻璃白 / 绿幕 / 纯透明，选完记住；
  - Esc 退出全屏，托盘菜单退出程序；
  - 数据全部取自中台 8897，不重复维护第二份状态。
"""
import io
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import (
    QColor,
    QFontDatabase,
    QIcon,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMenu,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from 对话面板 import ChatLogView

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
CFG_FILE = os.path.join(DATA, "overlay_cfg.json")
CHAT_LOG = os.path.join(DATA, "chat_log.jsonl")
HUB = "http://127.0.0.1:8897"
ACCENT = "#00b3a4"


def theme_tokens() -> dict:
    """采集界面也走同一套语义令牌；导入失败才退回旧的亮色值。"""
    try:
        from console_shell import tokens

        return tokens()
    except Exception:  # noqa: BLE001
        return {
            "window": "#ffffff", "card": "#ffffff", "text": "#1d1d1f",
            "muted": "#6e6e73", "faint": "#a1a1a6", "border": "rgba(0,0,0,26)",
            "accent": ACCENT, "accent_on": "#ffffff", "accent_text": ACCENT,
            "popup": "#ffffff", "popup_text": "#1d1d1f",
            "popup_border": "rgba(0,0,0,26)", "popup_hover": "rgba(0,0,0,18)",
            "disabled": "#a1a1a6",
        }


def theme_signature() -> tuple:
    try:
        from console_shell import theme_signature as signature

        return tuple(signature())
    except Exception:  # noqa: BLE001
        return ()


def overlay_qss(palette: dict | None = None) -> str:
    """采集界面的 QSS：卡片/文字/边框全部来自语义令牌。"""
    palette = palette or theme_tokens()
    try:
        from console_shell import font_family

        family = font_family()
    except Exception:  # noqa: BLE001 - 主题模块不可用时用默认字体
        family = "Alibaba PuHuiTi"
    return (
        f'QWidget{{font-family:"{family}";}}'
        f'QLabel{{background:transparent;color:{palette["text"]};}}'
        f'QLabel#ovTitle{{font-size:14pt;font-weight:600;color:{palette["muted"]};}}'
        f'QLabel#ovHint{{font-size:10pt;color:{palette["muted"]};}}'
        f'QLabel#ovSection{{font-size:12pt;color:{palette["muted"]};}}'
        f'QLabel#ovSong{{font-size:18pt;font-weight:600;color:{palette["text"]};}}'
        f'QLabel#ovMeta{{font-size:11pt;color:{palette["muted"]};}}'
        f'QLabel#ovLyric{{font-size:12pt;color:{palette["accent_text"]};}}'
        f'QLabel#ovQueue{{font-size:11pt;color:{palette["text"]};}}'
        f'QLabel#ovChat{{font-size:11pt;color:{palette["text"]};}}'
        f'QPushButton#ovClose{{font-size:14pt;color:{palette["muted"]};'
        f'background:{palette["popup_hover"]};border:none;border-radius:13px;}}'
        f'QFrame#ovCard{{background:{palette["card"]};'
        f'border:1px solid {palette["border"]};border-radius:14px;}}'
        f'QLabel#ovStage{{background:transparent;border:none;'
        f'border-radius:14px;color:{palette["muted"]};font-size:12pt;}}'
    )


def menu_qss(palette: dict | None = None) -> str:
    """直播采集界面的右键/托盘菜单：跟二级窗口同一套令牌。"""
    palette = palette or theme_tokens()
    return (
        f'QMenu{{background:{palette["popup"]};color:{palette["popup_text"]};'
        f'border:1px solid {palette["popup_border"]};border-radius:8px;padding:6px;}}'
        "QMenu::item{padding:6px 20px 6px 14px;border-radius:6px;}"
        f'QMenu::item:selected{{background:{palette["accent_tint"]};'
        f'color:{palette["text"]};}}'
        f'QMenu::separator{{height:1px;background:{palette["border"]};margin:4px 8px;}}'
    )


def load_json(path: str, default):
    from lib import jsonio

    data = jsonio.read_json(path)
    return default if data is None else data


def save_json(path: str, data) -> None:
    from lib import jsonio

    jsonio.write_json(path, data)


def get_json(url: str):
    try:
        with urllib.request.urlopen(url, timeout=3) as response:
            return json.loads(response.read().decode("utf-8", "ignore"))
    except Exception:
        return {}


def _line_of(item):
    """歌词行兼容两种形状：[文本, 时间] 或 [时间, 文本] 或对象。"""
    if isinstance(item, dict):
        return str(item.get("text") or ""), float(item.get("time") or 0)
    if isinstance(item, (list, tuple)) and len(item) >= 2:
        first, second = item[0], item[1]
        try:
            return str(second or ""), float(first)
        except Exception:
            pass
        try:
            return str(first or ""), float(second)
        except Exception:
            return str(first or ""), 0.0
    return "", 0.0


def app_icon():
    """窗口图标：assets/icons/desktop.svg 渲染成 QIcon，任务栏和托盘都用它。"""
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QPainter
    from PySide6.QtSvg import QSvgRenderer
    path = os.path.join(HERE, "assets", "icons", "desktop.svg")
    try:
        color = str(theme_tokens()["text"])
        markup = io.open(path, encoding="utf-8").read().replace("currentColor", color)
        renderer = QSvgRenderer(QByteArray(markup.encode("utf-8")))
        pix = QPixmap(64, 64)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        renderer.render(painter)
        painter.end()
        return QIcon(pix)
    except Exception:
        return QIcon()


PID_FILE = os.path.join(DATA, "overlay_pid.json")


def _single_instance() -> bool:
    """只允许一个采集窗口：第二个进程直接退出，避免重复窗口抢画面。"""
    try:
        import ctypes
        handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Global\\pymss_overlay")
        if ctypes.windll.kernel32.GetLastError() == 183:
            return False
        globals()["_OVERLAY_MUTEX"] = handle
        return True
    except Exception:
        return True


def _write_pid() -> None:
    try:
        save_json(PID_FILE, {"pid": os.getpid()})
    except Exception:
        pass


class Overlay(QWidget):
    def __init__(self):
        super().__init__()
        cfg = load_json(CFG_FILE, {})
        self.mode = str(cfg.get("bg") or "glass")
        self._pet_bg = ""
        self._pet_type = ""
        self._video = None

        self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint | Qt.Window)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("直播采集")
        self.setWindowIcon(app_icon())

        root = QVBoxLayout(self)
        root.setContentsMargins(10, 8, 10, 8)
        root.setSpacing(0)

        body = QHBoxLayout()
        body.setSpacing(10)
        body.setContentsMargins(0, 0, 0, 0)

        # ---- 左：直接引用播放器悬浮窗（封面、歌名、双语歌词、进度、排队都在里面）----
        from player_float import PlayerFloat
        self.player = PlayerFloat()
        self.player.setParent(self)
        self.player.setWindowFlags(Qt.Widget)
        self.player.setMinimumWidth(430)

        body.addWidget(self.player, 1)

        # ---- 中：大肥鱼舞台 ----
        self.stage = QLabel()
        self.stage.setObjectName("ovStage")
        self.stage.setAlignment(Qt.AlignCenter)
        self.stage.setMinimumSize(260, 460)
        stage_card = QFrame()
        stage_card.setObjectName("ovCard")
        stage_card.setFixedWidth(545)
        stage_card.setAttribute(Qt.WA_StyledBackground, True)
        stage_lay = QVBoxLayout(stage_card)
        stage_lay.setContentsMargins(8, 8, 8, 8)
        stage_lay.addWidget(self.stage)
        body.addWidget(stage_card, 0)

        # ---- 右：对话 ----
        right = QVBoxLayout()
        right.setSpacing(8)
        chat_section = QLabel("直播间对话")
        chat_section.setObjectName("ovSection")
        # 不要另造半成品：直接用对话面板那个视图，滚动、字号、平台图标都是现成的
        self.chat = ChatLogView(compact=False, channel="live")
        self.chat.setStyleSheet("")  # 用面板自己的样式
        right.addWidget(chat_section)
        right.addWidget(self.chat, 1)
        from PySide6.QtWidgets import QWidget as _W
        right_wrap = _W()
        right_wrap.setLayout(right)
        right_wrap.setMinimumWidth(480)
        right_card = QFrame()
        right_card.setAttribute(Qt.WA_StyledBackground, True)

        right_card.setObjectName("ovCard")
        right_card.setMinimumWidth(520)
        right_lay = QVBoxLayout(right_card)
        right_lay.setContentsMargins(10, 10, 10, 10)
        right_lay.addWidget(right_wrap)
        body.addWidget(right_card, 1)

        root.addLayout(body, 1)
        self._theme_sig = theme_signature()
        self.setStyleSheet(self._qss())

        self.timer = QTimer(self)
        self.timer.timeout.connect(self._tick)
        self.timer.start(1000)
        self._theme_timer = QTimer(self)
        self._theme_timer.setInterval(1200)
        self._theme_timer.timeout.connect(self._poll_theme)
        self._theme_timer.start()
        self._tick()

    # ---------- 外观 ----------
    def _qss(self) -> str:
        return overlay_qss()

    def _poll_theme(self) -> None:
        current = theme_signature()
        if current == self._theme_sig:
            return
        self._theme_sig = current
        self.setStyleSheet(self._qss())
        self.update()

    def nativeEvent(self, event_type, message):
        try:
            from lib import theme_bus

            if theme_bus.is_theme_message(message):
                self._theme_sig = theme_signature()
                self.setStyleSheet(self._qss())
                self.update()
                return True, 0
        except Exception:  # noqa: BLE001 - 非 Windows 消息就当普通事件
            pass
        return super().nativeEvent(event_type, message)

    def paintEvent(self, event):  # noqa: N802
        if self.mode == "green":
            painter = QPainter(self)
            painter.fillRect(self.rect(), QColor(0, 255, 0))
            return
        palette = theme_tokens()
        try:
            from console_shell import qcolor as css_color
        except Exception:  # noqa: BLE001
            css_color = QColor
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect().adjusted(1, 1, -1, -1)
        path = QPainterPath()
        path.addRect(rect)
        painter.fillPath(path, css_color(palette["window"]))
        painter.setPen(QPen(css_color(palette["border"]), 1))
        painter.drawPath(path)

    # ---------- 数据 ----------
    def _tick(self) -> None:
        # 播放器自己会拉 /state、/art、/progress，这里不再重复渲染一份
        pass

    @staticmethod
    def _lyric_text(current: dict) -> str:
        params = urllib.parse.urlencode({"queue_item_id": str(current.get("queue_item_id") or "")})
        art = get_json(HUB + "/art?" + params) or {}
        lines = art.get("lines") or []
        if not lines:
            return ""
        start_at = float(current.get("lyric_start") or 0)
        elapsed = max(0.0, time.time() - start_at) if start_at else 0.0
        text = ""
        for item in lines:
            item_text, item_start = _line_of(item)
            if item_start <= elapsed:
                text = item_text
            else:
                break
        return text

    @staticmethod
    def _chat_text() -> str:
        try:
            with open(CHAT_LOG, "r", encoding="utf-8", errors="ignore") as handle:
                lines = handle.readlines()[-12:]
        except Exception:
            return ""
        out = []
        for line in lines:
            try:
                item = json.loads(line)
            except Exception:
                continue
            text = str(item.get("text") or "").strip()
            if text:
                out.append("%s：%s" % (item.get("role") or "", text[:30]))
        return "\n".join(out)

    # ---------- 大肥鱼舞台 ----------
    def _hide_to_tray(self) -> None:
        """点圆叉最小化到任务栏，进程留着；真正退出走托盘菜单或控制台。"""
        self._was_fullscreen = self.isFullScreen()
        self.hide()


    def closeEvent(self, event):  # noqa: N802
        super().closeEvent(event)


    def keyPressEvent(self, event):  # noqa: N802
        if event.key() == Qt.Key_Escape:
            # 退出全屏 = 整个收起来，不留在桌面上当小窗口
            self._hide_to_tray()
            return
        super().keyPressEvent(event)

    def contextMenuEvent(self, event):  # noqa: N802
        menu = QMenu(self)
        menu.setStyleSheet(menu_qss())
        for key, label in (("glass", "玻璃白"), ("green", "绿幕")):
            action = menu.addAction(("● " if key == self.mode else "   ") + label)
            action.triggered.connect(lambda _checked=False, k=key: self._set_mode(k))
        menu.addSeparator()
        menu.addSeparator()
        menu.addAction("对话字号 +1", lambda: self._bump_chat_font(1))
        menu.addAction("对话字号 -1", lambda: self._bump_chat_font(-1))
        menu.addSeparator()
        menu.addAction("收起界面", self._hide_to_tray)
        menu.addAction("退出采集界面", QApplication.quit)
        menu.exec(event.globalPos())

    def _set_mode(self, mode: str) -> None:
        self.mode = mode
        cfg = load_json(CFG_FILE, {})
        cfg["bg"] = mode
        save_json(CFG_FILE, cfg)
        self.update()




    def resizeEvent(self, event):  # noqa: N802
        super().resizeEvent(event)
        if self._video is not None:
            self._layout_stage()
        if self._pet_type == "image" and self._pet_bg:
            self._paint_stage()


def main() -> None:
    if not _single_instance():
        print("已经有一个采集窗口在跑，本次不重复启动")
        return
    app = QApplication(sys.argv)
    fonts = os.path.join(HERE, "assets", "fonts")
    if os.path.isdir(fonts):
        for name in os.listdir(fonts):
            if name.lower().endswith((".ttf", ".otf")):
                QFontDatabase.addApplicationFont(os.path.join(fonts, name))
    # 隐藏窗口不算退出：托盘还在，点图标就回来
    app.setQuitOnLastWindowClosed(False)
    _write_pid()
    window = Overlay()
    window.showFullScreen()

    def _toggle_visible() -> None:
        if window.isVisible():
            window._hide_to_tray()
        else:
            if window._pet_type == "video" and window._pet_bg:
                window._apply_pet_bg()
            if getattr(window, "_was_fullscreen", True):
                window.showFullScreen()
            else:
                window.show()
                window.raise_()
                window.activateWindow()


    tray = QSystemTrayIcon(app_icon(), window)
    tray.setToolTip("大肥鱼直播采集界面")
    menu = QMenu()
    menu.setStyleSheet(menu_qss())
    menu.addAction("显示 / 隐藏", _toggle_visible)
    menu.addAction("全屏", window.showFullScreen)
    menu.addAction("退出采集界面", app.quit)
    tray.setContextMenu(menu)
    tray.activated.connect(lambda _reason: _toggle_visible())
    tray.show()

    sys.exit(app.exec())


if __name__ == "__main__":
    main()
