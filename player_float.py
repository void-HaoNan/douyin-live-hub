"""播放器悬浮窗：封面、歌名、双语歌词、进度、待播队列；可拖边缘缩放，字号跟着窗口走。

独立窗口版本，给直播时单独摆一块屏用；控制台里那份是内嵌的，两者读同一份 /state 与 /art。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import urllib.parse
import urllib.request

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QSize, QTimer, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QPixmap
from PySide6.QtWidgets import QApplication, QWidget

from lib.marquee import MarqueeState

STATE_URL = "http://127.0.0.1:8897/state"
ART_URL = "http://127.0.0.1:8897/art"
PROGRESS_URL = "http://127.0.0.1:8897/progress"
DEFAULT_ACCENT = "#39c5bb"
EDGE = 3
CORNER = 12
BASE_W, BASE_H = 420, 680
# 尺寸上限：基准的 1.6 倍（和 _scale() 的上限一致）。超过它只可能是跨屏 bug 写坏的。
MAX_W, MAX_H = int(BASE_W * 1.6), int(BASE_H * 1.6)
# 只显示歌词模式：默认一根歌词条，最小尺寸比完整模式小，才能拖成细长条
LYRICS_ONLY_W, LYRICS_ONLY_H = 420, 168
LYRICS_ONLY_MIN_W, LYRICS_ONLY_MIN_H = 260, 110
# /art 失败或返回空（纯音乐常见）时的有界重试：最多 3 次，第 2 次起退避。
ART_MAX_TRIES = 3
ART_RETRY_DELAYS = (0.0, 2.0, 5.0)


def _appearance() -> str:
    """当前实际深浅色；system 跟随 Windows / Qt，运行中切换也立刻生效。"""
    try:
        from lib import theme

        return str(theme.resolve(theme.appearance()))
    except Exception:  # noqa: BLE001 - 主题模块不可用时按亮色画
        return "light"


def _font_family() -> str:
    """主题字体：每次绘制现读，改 theme.json 不用重启悬浮窗。"""
    try:
        from lib import theme

        name = str(theme.font_name() or "")
        if name:
            return name
    except Exception:  # noqa: BLE001
        pass
    try:
        import fonts

        return str(fonts.install())
    except Exception:  # noqa: BLE001
        return "Alibaba PuHuiTi"


def float_palette(mode: str, appearance: str | None = None) -> dict:
    """悬浮窗色板：新接口带 appearance，旧接口退回只有 mode。"""
    import lib.float_style as style

    actual = appearance or _appearance()
    try:
        return dict(style.palette(mode, actual))
    except TypeError:
        return dict(style.palette(mode))


def _is_dark(mode: str) -> bool:
    import lib.float_style as style

    try:
        return bool(style.is_dark(mode, _appearance()))
    except TypeError:
        return bool(style.is_dark(mode))


def _card_bg(mode: str) -> tuple:
    import lib.float_style as style

    try:
        return tuple(style.card_bg_rgba(mode, _appearance()))
    except TypeError:
        return tuple(style.card_bg_rgba(mode))


def theme_values() -> dict:
    """主题值统一从 lib/theme.py 取，不再自己读两份文件。"""
    try:
        from lib.theme import values
        return values()
    except Exception:
        pass
    return _theme_values_file()


def _theme_values_file() -> dict:
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "data", "theme.json"), "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except Exception:
        return {}


def accent_color() -> str:
    try:
        from lib import theme

        return str(theme.accent())
    except Exception:  # noqa: BLE001
        return str(theme_values().get("accent") or DEFAULT_ACCENT)


def cover_mode() -> str:
    """封面样式跟控制台共用一份设置：square 方形 / vinyl 唱片。"""
    return str(theme_values().get("cover_mode") or "square")


def lyrics_only_enabled() -> bool:
    """设置 ui.float_lyrics_only：悬浮窗只留歌词和译文。

    每次现读 settings（settings 模块按 mtime 缓存），所以改完设置不用重启悬浮窗，
    下一秒的 refresh 就会换成新样式。
    """
    try:
        from lib import settings

        return bool(settings.get("ui.float_lyrics_only"))
    except Exception:  # noqa: BLE001 - 设置读不到就按完整悬浮窗画，不能空白
        return False


class PlayerFloat(QWidget):
    def __init__(self):
        super().__init__()
        # 登记当前进程，主题广播的 PID 过滤才会放行这个窗口；nativeEvent 只负责收消息。
        try:
            from lib import theme_bus

            theme_bus.register_process(os.getpid())
        except Exception:  # noqa: BLE001, S110 - 广播注册失败不影响悬浮窗
            pass
        # 不要用 Qt.Tool：带 WS_EX_TOOLWINDOW 的窗口在 OBS / 直播伴侣的「窗口采集」列表里
        # 根本不会出现（坑 181）。用普通顶层窗口，无边框照旧。
        self.setWindowFlags(Qt.FramelessWindowHint | Qt.Window | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setWindowTitle("播放器悬浮")
        self.setMouseTracking(True)
        self.resize(420, 680)
        self.setMinimumSize(340, 520)
        # 用户想要的逻辑尺寸：跨屏时 Qt 会按 DPR 把窗口再乘一遍（见 _snap_to_want_size）
        self._want_size = QSize(420, 680)
        self._fixing_size = False
        # 只显示歌词（设置 ui.float_lyrics_only）：默认关，外面那层完整悬浮窗不变
        self._lyrics_only = False
        self._normal_size = None
        # 背景样式（data/float_style.json）：card / ghost / green / black
        self._bg = "card"
        self._bg_mtime = None
        self.state = {}
        self.elapsed = 0.0
        self.duration = 0.0
        self.lyrics = []
        self.trans = {}
        self.lyric_start = 0.0
        self.lyric_key = ""
        self.cover_pix = None
        self.cover_path = ""
        self._drag = None
        self._resize_edges = Qt.Edges()
        self._resize_start = None
        self._pinned = True          # 置顶开关，默认置顶；和对话悬浮同一套 win_top 逻辑
        self._pin_rect = QRect()
        self._close_rect = QRect()
        self._close_hover = False
        self._pin_hover = False
        self._cover_rect = QRect()
        self.marquee_name = MarqueeState()
        self.marquee_lyric = MarqueeState()
        self.marquee_trans = MarqueeState()
        # 和控制台一样：唱片封面转起来，方形不转
        self.cover_angle = 0.0
        self.offset = 0.0          # 歌词起点，取 /state 的 current.lyric_start（和控制台同一个值）
        self.timer = QTimer(self)
        self.timer.timeout.connect(self.refresh)
        self.timer.start(1000)
        # 网络放后台线程：以前 refresh() 每秒在主线程做两次 HTTP，换歌时再拉一次 /art
        # （8 秒超时），中台一慢悬浮窗就卡。现在界面线程只读快照。
        self._snap_lock = threading.Lock()
        self._snap = {"state": {}, "progress": {}, "art": (None, None), "art_seq": 0}
        self._poll_key = ""
        self._poll_sig = None
        self._art_tries = 0
        self._art_retry_at = 0.0
        self._art_key = ""
        self._art_seq = 0
        self._art_applied = 0
        threading.Thread(target=self._poll_loop, daemon=True, name="float-poll").start()
        self.marquee_timer = QTimer(self)
        self.marquee_timer.setInterval(40)
        self.marquee_timer.timeout.connect(self._marquee_tick)
        self.marquee_timer.start()
        self._restore_geometry()
        self._apply_lyrics_mode(force=True)
        try:
            from lib import win_top
            win_top.set_topmost(self, self._pinned)
        except Exception:
            pass
        self._mark_alive()
        self.refresh()

    def _marquee_tick(self) -> None:
        if not self.isVisible() or self.isMinimized():
            return          # 收回/最小化时不画，40ms 一次的全窗重绘最费
        self.marquee_name.tick()
        self.marquee_lyric.tick()
        self.marquee_trans.tick()
        # 唱片封面慢慢转，和控制台一个观感；方形不转
        if getattr(self, "cover_style", "square") == "vinyl":
            from lib.cover import CoverSpinner
            if not hasattr(self, "_cover_spinner"):
                self._cover_spinner = CoverSpinner()
            playing = bool((self.state.get("current") or {})) and not self.state.get("paused")
            self.cover_angle = self._cover_spinner.tick(playing)
        self.update()

    # ---------- 缩放 ----------
    def _edges_at(self, pos) -> Qt.Edges:
        # 右上角图钉区不算缩放边，否则悬停图钉先变缩放光标、点图钉像拖窗
        if self._pin_zone().contains(pos):
            return Qt.Edges()
        edges = Qt.Edges()
        x, y, w, h = pos.x(), pos.y(), self.width(), self.height()
        if x <= EDGE:
            edges |= Qt.LeftEdge
        if x >= w - EDGE:
            edges |= Qt.RightEdge
        if y <= EDGE:
            edges |= Qt.TopEdge
        if y >= h - EDGE:
            edges |= Qt.BottomEdge
        if x <= CORNER and y <= CORNER:
            edges |= Qt.LeftEdge | Qt.TopEdge
        if x >= w - CORNER and y <= CORNER:
            edges |= Qt.RightEdge | Qt.TopEdge
        if x <= CORNER and y >= h - CORNER:
            edges |= Qt.LeftEdge | Qt.BottomEdge
        if x >= w - CORNER and y >= h - CORNER:
            edges |= Qt.RightEdge | Qt.BottomEdge
        return edges

    def _close_zone(self) -> QRect:
        """右上角最右边是关闭，置顶在它左边（用户要求）。"""
        s = self._scale()
        cw = int(20 * s)
        return QRect(self.width() - int(10 * s) - cw, int(8 * s), cw, cw)

    def _pin_zone(self) -> QRect:
        s = self._scale()
        cw = int(20 * s)
        gap = int(6 * s)
        close_r = self._close_zone()
        return QRect(close_r.left() - gap - cw, close_r.top(), cw, cw)

    def _toggle_pin(self) -> None:
        self._pinned = not self._pinned
        try:
            from lib import win_top
            win_top.set_topmost(self, self._pinned)
        except Exception:
            pass
        self._save_geometry()
        self.update()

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
            # 先把「想要的尺寸」记下来再 setGeometry：resizeEvent 里会拿它当基准，
            # 记晚了会被当成跨屏放大，当场就被钉回旧尺寸（拖边缘会一卡一卡）。
            self._want_size = rect.size()
            self.setGeometry(rect)
            if self.size() != self._want_size:
                self._want_size = self.size()  # 被最小尺寸之类夹过，以实际落地为准
            return
        if self._drag is not None and event.buttons() & Qt.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag)
            return
        pos = event.position().toPoint()
        over = self._pin_zone().contains(pos)
        over_close = self._close_zone().contains(pos)
        if over != self._pin_hover or over_close != self._close_hover:
            self._pin_hover = over
            self._close_hover = over_close
            self.update()
        if over or over_close:
            self.setCursor(Qt.PointingHandCursor)
            return
        if over:
            self.setCursor(Qt.PointingHandCursor)   # 图钉区给手型，不给缩放光标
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

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if self._close_rect.isValid() and self._close_rect.contains(pos):
                self.close()          # 关掉悬浮窗进程，控制台按钮会自动变回「悬浮」
                return
            if self._pin_rect.isValid() and self._pin_rect.contains(pos):
                self._toggle_pin()
                return
            edges = self._edges_at(pos)
            if edges != Qt.Edges():
                self._resize_edges = edges
                self._resize_start = (event.globalPosition().toPoint(), QRect(self.geometry()))
                return
            self._drag = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        self._drag = None
        self._resize_edges = Qt.Edges()
        self._resize_start = None
        super().mouseReleaseEvent(event)

    def mouseDoubleClickEvent(self, event):
        # 双击封面 = 收回悬浮窗（控制台那边轮询进程退出，会把按钮改回「悬浮」）
        self.close()
        return

    # ---------- 记住位置 ----------
    def _pos_file(self) -> str:
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(here, "data", "float_pos.json")

    def _restore_geometry(self) -> None:
        try:
            with open(self._pos_file(), "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            self._pinned = bool(data.get("pinned", True))
            minimum = self.minimumSize()
            # 先把落在哪块屏算出来，尺寸跟着那块屏的可用区域夹一遍：
            # 跨屏 bug 会把 8623×14193 这种尺寸写进文件，不夹的话一启动就是巨窗。
            screen = QApplication.screenAt(QPoint(int(data.get("x") or 0), int(data.get("y") or 0)))
            screen = screen or QApplication.primaryScreen()
            area = screen.availableGeometry()
            width = int(data.get("w") or 0) or self.width()
            height = int(data.get("h") or 0) or self.height()
            if not (minimum.width() <= width <= MAX_W) or not (minimum.height() <= height <= MAX_H):
                # 越界的值只可能是旧版跨屏 bug 放大的，恢复默认，别让它带着巨窗启动
                width, height = BASE_W, BASE_H
            width = max(minimum.width(), min(width, area.width()))
            height = max(minimum.height(), min(height, area.height()))
            self.resize(width, height)
            self._want_size = QSize(width, height)
            x, y = int(data.get("x") or 0), int(data.get("y") or 0)
            x = max(area.left(), min(x, area.right() - width + 1))
            y = max(area.top(), min(y, area.bottom() - height + 1))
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

    def moveEvent(self, event):
        super().moveEvent(event)
        self._save_geometry()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._save_geometry()
        if self._fixing_size or self._want_size is None:
            return
        if self.size() != self._want_size:
            # 不是用户拖边缘改的尺寸（跨屏 DPI 换算会乘一遍 DPR）：当场钉回去，
            # 同步做是为了不让它先按放大后的尺寸画一帧（异步会闪一下）。
            self._snap_to_want_size()

    def event(self, event):
        if event.type() in (QEvent.Type.ScreenChangeInternal, QEvent.Type.DevicePixelRatioChange):
            QTimer.singleShot(0, self._snap_to_want_size)
        return super().event(event)

    def _snap_to_want_size(self) -> None:
        """跨屏时把尺寸还原成用户想要的逻辑尺寸。

        2026-11-03 实测：无边框窗口在 1.0 / 1.25 两块屏之间连续拖动，每跨一次边界尺寸就被
        乘一次 1.25（420×680 → 525×850 → 656×1063 …，一路涨到 8623×14193 还写进了
        float_pos.json）。Qt 把 WM_DPICHANGED 的物理尺寸当逻辑尺寸用了，这里只认用户拖边缘
        缩放时记下的 _want_size，别的来源改尺寸一律不接受。
        """
        want = getattr(self, "_want_size", None)
        if self._fixing_size or want is None or self.size() == want:
            return
        self._fixing_size = True
        try:
            self.resize(want)
        finally:
            self._fixing_size = False
        self._save_geometry()

    def _pid_file(self) -> str:
        here = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(here, "data", "float_pid.json")

    def _mark_alive(self) -> None:
        """告诉控制台「我开着」：控制台靠这个文件同步按钮，不依赖父子进程关系。"""
        try:
            os.makedirs(os.path.dirname(self._pid_file()), exist_ok=True)
            with open(self._pid_file(), "w", encoding="utf-8") as handle:
                json.dump({"pid": os.getpid(), "at": time.time()}, handle)
        except Exception:
            pass

    def _mark_closed(self) -> None:
        try:
            path = self._pid_file()
            with open(path, "r", encoding="utf-8-sig") as handle:
                if int(json.load(handle).get("pid") or 0) == os.getpid():
                    os.remove(path)
        except Exception:
            pass

    def closeEvent(self, event):
        self._save_geometry()
        self._mark_closed()
        super().closeEvent(event)
        # 窗口关了就把进程退掉：否则控制台看到进程还活着，按钮永远停在「收回」
        from PySide6.QtWidgets import QApplication as _App
        _App.instance().quit()
        QTimer.singleShot(300, lambda: os._exit(0))

    # ---------- 数据 ----------
    @staticmethod
    def _task_key(current: dict) -> str:
        """当前播放任务的唯一键：优先 queue_item_id，缺了才退回 歌名|ID。

        轮询和 refresh 必须用同一个键，否则 /art 按任务键取回、refresh 按歌名比对，
        取到的封面歌词永远不会应用。
        """
        song_id = str(current.get("song_id") or "")
        song = str(current.get("song") or "")
        return str(current.get("queue_item_id") or (song_id + "|" + song))

    @staticmethod
    def _art_signature(current: dict) -> tuple:
        """封面/歌词请求依赖的元数据；同一任务下后到的平台/真实 ID 也要触发重取。"""
        return (str(current.get("song") or ""),
                str(current.get("song_id") or ""),
                str(current.get("platform") or ""),
                str(current.get("media_id") or ""),
                str(current.get("artist") or ""))

    def _poll_loop(self) -> None:
        """后台拉 /state、/progress 和换歌时的 /art；界面线程只读快照。"""
        while True:
            try:
                with urllib.request.urlopen(STATE_URL, timeout=3) as resp:
                    state = json.loads(resp.read().decode("utf-8", "ignore"))
                progress = None
                try:
                    with urllib.request.urlopen(PROGRESS_URL, timeout=2) as resp:
                        progress = json.loads(resp.read().decode("utf-8", "ignore"))
                except Exception:  # noqa: BLE001 - 进度拉不到就沿用上一拍，不能写成 {}
                    progress = None
                # 先把状态和进度交给界面，再去等 /art 的 8 秒网络；否则换歌时整窗停着。
                with self._snap_lock:
                    self._snap["state"] = state
                    if progress is not None:
                        self._snap["progress"] = progress
                current = state.get("current") or {}
                song = str(current.get("song") or "")
                if song:
                    key = self._task_key(current)
                    sig = self._art_signature(current)
                    if key != self._poll_key or sig != self._poll_sig:
                        self._poll_key = key
                        self._poll_sig = sig
                        self._art_tries = 0
                        self._art_retry_at = 0.0
                    if (self._art_tries < ART_MAX_TRIES
                            and time.monotonic() >= self._art_retry_at):
                        art = self._fetch_art(current)
                        self._art_tries += 1
                        if art and (art.get("cover") or art.get("lines") or art.get("trans")):
                            self._art_tries = ART_MAX_TRIES
                        else:
                            delay = ART_RETRY_DELAYS[min(self._art_tries - 1,
                                                         len(ART_RETRY_DELAYS) - 1)]
                            self._art_retry_at = time.monotonic() + delay
                        if art is not None:
                            with self._snap_lock:
                                self._art_seq += 1
                                self._snap["art"] = (key, art)
                                self._snap["art_seq"] = self._art_seq
                else:
                    self._poll_key = ""
                    self._poll_sig = None
                    self._art_tries = 0
                    self._art_retry_at = 0.0
            except Exception:  # noqa: BLE001, S110 - 中台没起就下一拍再试
                pass
            time.sleep(1)

    @staticmethod
    def _fetch_art(current: dict) -> dict | None:
        """换歌时拉一次封面/歌词；跑在后台线程里，8 秒超时也不卡界面。"""
        song = str(current.get("song") or "")
        song_id = str(current.get("song_id") or "")
        try:
            platform = str(current.get("platform") or "")
            if platform and platform != "netease":
                params = {"q": song, "platform": platform,
                          "artist": str(current.get("artist") or "")}
                media_id = str(current.get("media_id") or "")
                if media_id:
                    # 跨平台真实 ID 单独传；song_id 可能是网易云的封面/歌词 ID，不能混用。
                    params["media_id"] = media_id
            elif song_id:
                params = {"id": song_id}
            else:
                params = {"q": song}
            params["queue_item_id"] = str(current.get("queue_item_id") or "")
            url = ART_URL + "?" + urllib.parse.urlencode(params)
            with urllib.request.urlopen(url, timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            return None if data.get("stale") else data
        except Exception:  # noqa: BLE001 - 取不到就等下一拍
            return None

    def _apply_art(self, data: dict) -> None:
        self.lyrics = data.get("lines") or []
        raw = data.get("trans") or {}
        if isinstance(raw, list):
            self.trans = {int(float(pair[0])): str(pair[1]) for pair in raw
                          if isinstance(pair, (list, tuple)) and len(pair) >= 2}
        else:
            self.trans = {int(k): str(v) for k, v in raw.items()}
        cover = str(data.get("cover") or "")
        if cover and os.path.exists(cover):
            if cover != self.cover_path:
                self.cover_path = cover
                self.cover_pix = QPixmap(cover)
        else:
            # 新任务没封面（纯音乐/取图失败）时不能继续挂着上一首的封面。
            self.cover_path = ""
            self.cover_pix = None

    def nativeEvent(self, event_type, message):
        """收到「主题变了」广播立刻重画：和控制台、对话窗同一刻换色。"""
        try:
            from lib import theme_bus

            if theme_bus.is_theme_message(message):
                self.update()
                return True, 0
        except Exception:  # noqa: BLE001 - 广播处理失败不影响正常事件
            pass
        return super().nativeEvent(event_type, message)

    def refresh(self) -> None:
        try:
            self.cover_style = cover_mode()  # 封面样式跟控制台设置走，改完这边自动跟上
            with self._snap_lock:
                state = self._snap.get("state") or {}
                progress = self._snap.get("progress") or {}
                art_key, art = self._snap.get("art") or (None, None)
                art_seq = int(self._snap.get("art_seq") or 0)
            self.state = state
            current = state.get("current") or {}
            # 歌词起点只认 /state 这一份（控制台用的也是它）；以前这里取 /art 返回的
            # lyric_start，两边不是同一个数，悬浮窗的歌词就会比播放器快半拍。
            self.offset = float(current.get("lyric_start") or 0)
            key = self._task_key(current)
            if key != self.lyric_key:
                self.lyric_key = key
                self.lyrics, self.trans, self.lyric_start = [], {}, 0.0
                self._art_applied = 0
            if art is not None and art_key == key:
                # 同一任务元数据后到时 art_seq 会变，新的封面歌词仍要重新应用；
                # 没有 seq 的旧快照（测试/手工写入）按任务键判断一次。
                fresh = (art_seq != self._art_applied) if art_seq else (art_key != self._art_key)
                if fresh:
                    self._art_applied = art_seq
                    self._art_key = key
                    self._apply_art(art)
            self.elapsed = float(progress.get("elapsed") or 0)
            self.duration = float(progress.get("duration") or 0)
        except Exception:  # noqa: BLE001, S110 - 一次刷新失败不影响窗口
            pass
        # 「只显示歌词」随设置热切换：改完设置 1 秒内这里就会换成新样式
        self._apply_lyrics_mode()
        self.update()

    def _lyric_pair(self):
        # 和控制台同一个实现（lib/lyric.py）：没到第一句就返回空，
        # 以前这里默认取第 0 行，导致悬浮窗提前唱第一句、控制器却显示「还没开始」。
        try:
            from lib.lyric import pair as _pair
        except Exception:
            return "", ""
        lines = self.lyrics or []
        if not lines:
            return "", ""
        text, trans, _stamp = _pair(lines, self.trans, self.elapsed + self.offset)
        return text, trans

    # ---------- 只显示歌词 ----------
    def _apply_lyrics_mode(self, force: bool = False) -> None:
        """按设置切换「只显示歌词」：窗口收成一条歌词条，关掉再还原成原来的尺寸。

        窗口尺寸走 _want_size（跨屏 DPI 那套钳制只认它）；切换期间置 _fixing_size，
        否则 resizeEvent 会立刻把尺寸钉回旧值。
        """
        want = lyrics_only_enabled()
        if not force and want == self._lyrics_only:
            return
        was = self._lyrics_only
        # 只记真正「完整悬浮窗」下的尺寸：上次退出时如果就是歌词条，
        # float_pos.json 里存的是 420×168，不能拿它当还原尺寸。
        if want and not was and self.height() > LYRICS_ONLY_H * 2:
            self._normal_size = QSize(self.size())
        self._lyrics_only = want
        self.setMinimumSize(*((LYRICS_ONLY_MIN_W, LYRICS_ONLY_MIN_H) if want
                              else (340, 520)))
        if want:
            target = QSize(LYRICS_ONLY_W, LYRICS_ONLY_H)
        elif was:
            # 从歌词条切回完整窗：还原开歌词条之前的尺寸，没记过就用基准尺寸
            target = QSize(self._normal_size or QSize(BASE_W, BASE_H))
        else:
            # 启动时本来就是完整窗：尺寸已经由 _restore_geometry 恢复过，别覆盖
            target = None
        if target is not None:
            self._fixing_size = True
            try:
                self.resize(target)
                self._want_size = QSize(target)
            finally:
                self._fixing_size = False
        self.update()

    # ---------- 绘制 ----------
    def _scale(self) -> float:
        """字号随窗口缩放：420×680 为 1.0。"""
        # 字号下限 1.0：任何窗口下正文字号都不低于 16
        return max(1.0, min(1.6, min(self.width() / 420.0, self.height() / 680.0)))

    def _bg_mode(self) -> str:
        """背景样式：card / ghost / green / black；文件改了下一次重绘就生效。"""
        import lib.float_style as style

        try:
            mtime = os.path.getmtime(style.FILE)
        except OSError:
            return "card"
        if mtime != self._bg_mtime:
            self._bg_mtime = mtime
            self._bg = style.read()
        return self._bg if self._bg in style.MODES else "card"

    def _paint_lyrics_only(self, painter, w, h, dark, accent, dim_color) -> None:
        """只画当前歌词 + 译文：上下居中，长句照样走滚动。"""
        s = max(1.0, min(1.6, w / float(LYRICS_ONLY_W)))
        pad = int(18 * s)
        line, trans = self._lyric_pair()
        lyric_text = line if line else "纯音乐，请欣赏"
        lyric_h = int(38 * s)
        trans_h = int(26 * s)
        block_h = lyric_h + (trans_h if trans else 0)
        top = max(0, (h - block_h) // 2)

        def paint_one(text, rect, color, size, bold, marquee):
            font = QFont(_font_family(), max(10, round(size * s)))
            font.setBold(bold)
            painter.setFont(font)

            def draw(rr, off):
                width = painter.fontMetrics().horizontalAdvance(text)
                if width <= rr.width():
                    painter.drawText(rr, Qt.AlignCenter, text)
                else:
                    painter.drawText(QRect(rr.left() + off, rr.top(), width + 4, rr.height()),
                                     Qt.AlignLeft | Qt.AlignVCenter, text)

            def paint(rr, off):
                if dark:
                    painter.setPen(QColor(0, 0, 0, 150))
                    draw(rr.translated(1, 1), off)
                painter.setPen(color)
                draw(rr, off)

            marquee.draw(painter, text, rect, paint)

        paint_one(lyric_text, QRect(pad, top, w - pad * 2, lyric_h),
                  accent if line else dim_color, 24, True, self.marquee_lyric)
        if trans:
            paint_one(trans, QRect(pad, top + lyric_h, w - pad * 2, trans_h),
                      accent, 15, False, self.marquee_trans)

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
        accent = QColor(accent_color())
        family = _font_family()

        def font(size, bold=False):
            f = QFont(family, max(10, int(round(size * s))))
            f.setBold(bold)
            painter.setFont(f)
            return painter.fontMetrics()

        bg = self._bg_mode()
        dark = _is_dark(bg)
        colors = float_palette(bg)
        fg = QColor(*colors["fg"])
        meta_color = QColor(*colors["meta"])
        dim_color = QColor(*colors["dim"])
        head_color = QColor(*colors["head"])
        track_color = QColor(*colors["track"])
        line_color = QColor(*colors["line"])
        try:
            from console_shell import qcolor as css_color
            from console_shell import tokens as theme_tokens

            theme_colors = theme_tokens()
            danger = css_color(theme_colors["danger"])
            danger_cross = css_color(theme_colors["card"])
            shadow = css_color(theme_colors["shadow"])
        except Exception:  # noqa: BLE001 - 主题模块不可用时按悬浮色板画
            danger = QColor(224, 68, 62)
            danger_cross = QColor(colors["fg"][0], colors["fg"][1], colors["fg"][2])
            shadow = QColor(0, 0, 0, 80 if dark else 18)

        # 背景色统一走 float_style.card_bg_rgba（和对话悬浮同一条代码路径，
        # 透明度由主题面板那个旋钮一起控制，不各写一套）
        painter.setPen(QPen(QColor(*colors["border"])))
        painter.setBrush(QColor(*_card_bg(bg)))
        # 四种模式都画圆角：绿幕/黑幕以前是方角，切换时会突然变成硬边方块
        painter.drawRoundedRect(QRect(0, 0, w - 1, h - 1), int(18 * s), int(18 * s))
        painter.setBrush(Qt.NoBrush)

        # 置顶图钉：隐藏式，悬停右上角才显示（和对话悬浮同一素材、同一 win_top 逻辑）
        pin_r = self._pin_zone()
        self._pin_rect = pin_r
        show_btns = self._pin_hover or self._close_hover
        if show_btns:
            from lib import win_top
            pcol = fg.name() if self._pinned else meta_color.name()
            ppix = win_top.pin_pixmap(pcol, int(12 * s))
            painter.setPen(Qt.NoPen)
            painter.setBrush(shadow)
            painter.drawEllipse(pin_r)
            painter.setBrush(Qt.NoBrush)
            if not ppix.isNull():
                ir = QRect(pin_r.center().x() - int(6 * s), pin_r.center().y() - int(6 * s),
                           int(12 * s), int(12 * s))
                painter.drawPixmap(ir, ppix)

        # 关闭按钮：和图钉并排常显，悬停变红
        close_r = self._close_zone()
        self._close_rect = close_r
        if show_btns:
            painter.setPen(Qt.NoPen)
            painter.setBrush(danger if self._close_hover else shadow)
            painter.drawEllipse(close_r)
            painter.setBrush(Qt.NoBrush)
            # 用浮点算圆心，整数除/取整会让叉叉看起来偏右下
            cx = close_r.x() + close_r.width() / 2.0
            cy = close_r.y() + close_r.height() / 2.0
            half = max(3.0, 3.6 * s)
            cross = danger_cross if self._close_hover else fg
            pen = QPen(cross, max(1.0, 1.3 * s))
            pen.setCapStyle(Qt.RoundCap)
            painter.setPen(pen)
            painter.drawLine(QPointF(cx - half, cy - half), QPointF(cx + half, cy + half))
            painter.drawLine(QPointF(cx + half, cy - half), QPointF(cx - half, cy + half))

        def text(rect, flags, value, color):
            """深色背景/透明底上给文字描一层投影，压在画面上也看得清。"""
            if dark:
                painter.setPen(QColor(0, 0, 0, 150))
                painter.drawText(rect.translated(1, 1), flags, value)
            painter.setPen(color)
            painter.drawText(rect, flags, value)

        # 只显示歌词：封面、歌名、进度、排队全不画，只留当前歌词 + 译文
        if self._lyrics_only:
            self._paint_lyrics_only(painter, w, h, dark, accent, dim_color)
            return

        current = self.state.get("current") or {}
        queue = self.state.get("queue") or []
        pad = int(24 * s)
        row_song, row_meta, row_prog, row_lyric, row_trans = (
            int(40 * s), int(30 * s), int(26 * s), int(34 * s), int(30 * s))
        row_head, row_item = int(30 * s), int(28 * s)
        hint_h = int(26 * s)   # 最底部那行状态提示
        text_h = row_song + row_meta + row_prog + row_lyric + row_trans
        # 上下两块内容以分隔条为轴、到分隔条的间距相等，整体再在窗口里居中
        shown_rows = max(1, min(len(queue), 4))
        lower_h = row_head + row_item * shown_rows + hint_h
        gap = int(24 * s)
        cover_size = max(int(88 * s), min(w - pad * 2, int(h * 0.40),
                                          h - text_h - lower_h - gap * 2 - int(42 * s)))
        upper_h = cover_size + int(18 * s) + text_h
        total_h = upper_h + lower_h + gap * 2
        start_y = max(int(12 * s), (h - total_h) // 2)
        upper_top = start_y
        divider_y = upper_top + upper_h + gap
        lower_top = divider_y + gap
        cover_rect = QRect((w - cover_size) // 2, upper_top, cover_size, cover_size)
        self._cover_rect = cover_rect
        # 封面样式跟控制台同一套：方形是圆角方图，唱片是圆形 + 慢慢转
        mode = getattr(self, "cover_style", "square")
        from lib.cover import render_cover
        if self.cover_pix is not None and not self.cover_pix.isNull():
            painter.drawPixmap(cover_rect, render_cover(
                self.cover_pix, cover_rect.width(), mode, self.cover_angle))
        else:
            painter.setPen(Qt.NoPen)
            painter.setBrush(track_color)
            if mode == "vinyl":
                painter.drawEllipse(cover_rect)
            else:
                radius = int(10 * s)
                painter.drawRoundedRect(cover_rect, radius, radius)
            painter.setBrush(Qt.NoBrush)
        y = cover_rect.bottom() + int(18 * s)
        metrics = font(24, True)
        painter.setPen(fg)
        song_text = f"《{current.get('song') or '没在放歌'}》"
        # 长歌名要省略，不然居中绘制会两头都被窗口裁掉
        song_text = metrics.elidedText(song_text, Qt.ElideRight, w - pad * 2)
        name_rect = QRect(pad, y, w - pad * 2, row_song)
        def paint_name(r, off):
            width = painter.fontMetrics().horizontalAdvance(song_text)

            def draw(rr):
                if width <= rr.width():
                    painter.drawText(rr, Qt.AlignCenter, song_text)
                else:
                    painter.drawText(QRect(rr.left() + off, rr.top(), width + 4, rr.height()),
                                     Qt.AlignLeft | Qt.AlignVCenter, song_text)

            if dark:
                painter.setPen(QColor(0, 0, 0, 150))
                draw(r.translated(1, 1))
            painter.setPen(fg)
            draw(r)
        self.marquee_name.draw(painter, song_text, name_rect, paint_name)
        y += row_song

        font(16)
        painter.setPen(meta_color)
        kind = "本机翻唱" if current.get("mode") == "cover" else "原曲"
        text(QRect(pad, y, w - pad * 2, row_meta), Qt.AlignCenter,
             f"{kind} · 点歌人 {current.get('user') or '主播'}", meta_color)
        y += row_meta

        if self.duration > 0:
            ratio = max(0.0, min(1.0, self.elapsed / self.duration))
            # 厚度跟着控制台的进度条走：4 像素、圆角 2，别再一套 3 一套 4
            bar_h = 4
            painter.setPen(Qt.NoPen)
            painter.setBrush(track_color)
            painter.drawRoundedRect(pad, y + (row_prog - bar_h) // 2, w - pad * 2, bar_h, 2, 2)
            painter.setBrush(accent)
            painter.drawRoundedRect(pad, y + (row_prog - bar_h) // 2,
                                    int((w - pad * 2) * ratio), bar_h, 2, 2)
            painter.setBrush(Qt.NoBrush)
        y += row_prog

        # 歌词块（原文+译文）在剩余空间里上下居中、左右居中
        lyric_block_h = row_lyric + row_trans
        meta_bottom = cover_rect.bottom() + int(18 * s) + row_song + row_meta + row_prog
        lyric_top = meta_bottom + max(0, (divider_y - meta_bottom - lyric_block_h) // 2)
        y = lyric_top
        line, trans = self._lyric_pair()
        font(19, True)
        lyric_color = accent if line else dim_color
        painter.setPen(lyric_color)
        lyric_text = line if line else "纯音乐，请欣赏"
        lyric_rect = QRect(pad, y, w - pad * 2, row_lyric)
        def paint_lyric(r, off):
            width = painter.fontMetrics().horizontalAdvance(lyric_text)

            def draw(rr):
                if width <= rr.width():
                    painter.drawText(rr, Qt.AlignCenter, lyric_text)
                else:
                    painter.drawText(QRect(rr.left() + off, rr.top(), width + 4, rr.height()),
                                     Qt.AlignLeft | Qt.AlignVCenter, lyric_text)

            if dark:
                painter.setPen(QColor(0, 0, 0, 150))
                draw(r.translated(1, 1))
            painter.setPen(lyric_color)
            draw(r)
        self.marquee_lyric.draw(painter, lyric_text, lyric_rect, paint_lyric)
        y += row_lyric

        font(16)
        # 译文也用主题色：以前译文是灰的，和控制台那两行对不上
        trans_color = accent if trans else dim_color
        painter.setPen(trans_color)
        if trans:
            trans_rect = QRect(pad, y, w - pad * 2, row_trans)
            def paint_trans(r, off, text=trans):
                width = painter.fontMetrics().horizontalAdvance(text)

                def draw(rr):
                    if width <= rr.width():
                        painter.drawText(rr, Qt.AlignCenter, text)
                    else:
                        painter.drawText(QRect(rr.left() + off, rr.top(), width + 4, rr.height()),
                                         Qt.AlignLeft | Qt.AlignVCenter, text)

                if dark:
                    painter.setPen(QColor(0, 0, 0, 150))
                    draw(r.translated(1, 1))
                painter.setPen(trans_color)
                draw(r)
            self.marquee_trans.draw(painter, trans, trans_rect, paint_trans)
        y += row_trans

        # 分隔条固定在窗口中线，上下留白相等
        painter.setPen(QPen(line_color))
        painter.drawLine(pad, divider_y, w - pad, divider_y)

        # 下半区：排队标题 + 行
        preparing = self.state.get("preparing") or {}
        now = time.time()
        metrics = font(16)
        shown = queue[:shown_rows] if queue else []
        y = lower_top
        font(16, True)
        painter.setPen(head_color)
        text(QRect(pad, y, w - pad * 2, row_head), Qt.AlignCenter, "排队", head_color)
        y += row_head

        font(16)
        if shown:
            for index, item in enumerate(shown, 1):
                song = str(item.get("song") or "")
                who = str(item.get("user") or "")
                at = float(item.get("at") or 0)
                waited = max(0, int(now - at)) if at else 0
                row_text = f"{index}. {song} · {who} · 已等 {waited} 秒"
                if str(preparing.get("song") or "") == song and song != str(current.get("song") or ""):
                    row_text += " · 准备中"
                painter.setPen(fg)
                text(QRect(pad, y, w - pad * 2, row_item), Qt.AlignLeft | Qt.AlignVCenter,
                     metrics.elidedText(row_text, Qt.ElideRight, w - pad * 2), fg)
                y += row_item
        else:
            painter.setPen(dim_color)
            text(QRect(pad, y, w - pad * 2, row_head), Qt.AlignCenter, "队列空着", dim_color)

        # 最底部一行小提示：正在准备翻唱时显示推理进度和已等秒数，其余时候说明当前状态
        hint_y = h - int(14 * s) - hint_h
        metrics = font(13)
        hint = ""
        preparing_song = str(preparing.get("song") or "")
        playing_song = str(current.get("song") or "")
        # 正在准备的那首如果就是眼下这首（重复预处理时会出现），别把它说成「在准备」，
        # 否则播放中底部一直停在「正在准备翻唱《X》」，看着像卡住。
        if preparing_song and preparing_song != playing_song:
            waited = max(0, int(now - float(preparing.get("started") or now)))
            hint = f"正在准备翻唱《{preparing_song}》· 已等 {waited} 秒"
        elif playing_song:
            hint = "正在播放 · 说话时会自动压低音乐"
        else:
            hint = "空闲中 · 等一首歌开个头"
        painter.setPen(dim_color)
        text(QRect(pad, hint_y, w - pad * 2, hint_h),
             Qt.AlignCenter, metrics.elidedText(hint, Qt.ElideRight, w - pad * 2), dim_color)


def _parent_pid() -> int:
    """控制台拉起时带 --parent <pid>；手动启动就是 0（不跟随任何进程）。

    为什么要这个：播放器悬浮是独立进程，控制台被强杀/崩了的时候它自己不知道，
    会留下一个孤儿窗口（2026-11-08 用户问「退出控制台它会不会一起退」）。
    """
    for index, arg in enumerate(sys.argv):
        if arg == "--parent" and index + 1 < len(sys.argv):
            try:
                return int(sys.argv[index + 1])
            except ValueError:
                return 0
    return 0


def _watch_parent(app, pid: int) -> None:
    """父进程（控制台）没了就自己退出。"""
    if pid <= 0:
        return
    try:
        import psutil
    except Exception:  # noqa: BLE001 - 没有 psutil 就不守护
        return

    timer = QTimer()
    timer.setInterval(3000)

    def check() -> None:
        if not psutil.pid_exists(pid):
            app.quit()

    timer.timeout.connect(check)
    timer.start()


def main() -> int:
    app = QApplication(sys.argv)
    try:
        import fonts

        app.setFont(fonts.base_font(10))
    except Exception:  # noqa: BLE001 - 字体拿不到就用系统默认
        pass
    window = PlayerFloat()
    window.show()
    _watch_parent(app, _parent_pid())
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
