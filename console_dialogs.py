"""控制台的几个对话框：歌单、选歌、主题、取 Cookie、保存。

P7 拆分产物（第 3 步）：原来都在 控制台.py 里。依赖单向下沉：
console_dialogs → console_widgets（列表行/开关）/ console_helpers（桌面图标）/ console_state。
主题色和背景图读 `console_state.ACCENT` / `console_state.BG_IMAGE`，换主题时对话框跟着变。
"""
from __future__ import annotations

import threading

from PySide6.QtCore import QSize, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSlider,
    QVBoxLayout,
    QWidget,
)

import console_state as state
from console_helpers import _desktop_icon
from console_shell import (
    ThemeAwareDialog,
    dialog_header,
    make_card,
    standard_button,
)
from console_state import THEME_COLORS
from console_widgets import (
    NoWheelCombo,
    ToggleSwitch,
    _PickRow,
    install_rounded_popup,
)
from lib import theme


def qr_backdrop() -> str:
    """二维码永远是白底黑码：扫码库按白底生成，跟着暗色变黑就扫不出来。"""
    return str(theme.palette("light", state.ACCENT)["qr"])


class SongsDialog(ThemeAwareDialog):
    """歌单里的歌，用原生列表做虚拟化，几千首也不卡；封面按可见区域懒加载。"""

    def __init__(self, parent, name, songs, current=("", "")):
        super().__init__(parent)
        import queue as _queue

        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle(name or "歌单")
        self.setFixedWidth(420)
        self.picked = None
        self._songs = [s if isinstance(s, dict) else {"name": str(s), "cover": ""} for s in songs]
        self._cover_cache = {}
        self._pending = set()
        self._queue = _queue.Queue()

        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        layout.addLayout(dialog_header(self, name or "歌单", f"共 {len(self._songs)} 首"))
        hint = QLabel("点一首直接放，封面滑到哪加载到哪")
        hint.setObjectName("h")
        layout.addWidget(hint)

        # 两千多首靠滚是找不到的，加个搜索框按歌名过滤
        from PySide6.QtWidgets import QLineEdit
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        self.search = QLineEdit()
        self.search.setPlaceholderText("搜歌名")
        self.search.setFixedHeight(34)
        self.search.textChanged.connect(self._filter_songs)
        search_row.addWidget(self.search, 1)
        # 一万首靠滚是找不到的：打开列表已经会自动跳到正在播那首，
        # 这个按钮是给「翻到别处又丢了位置」的时候一键回位（2026-11-10 用户要的）
        self.locate_btn = QPushButton("定位当前")
        self.locate_btn.setFixedSize(78, 34)
        self.locate_btn.clicked.connect(self._scroll_to_current)
        search_row.addWidget(self.locate_btn)
        layout.addLayout(search_row)

        self.list = QListWidget()
        self.list.setIconSize(QSize(40, 40))
        self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(QListWidget.ScrollPerPixel)
        cur_id, cur_name = (str(current[0] or ""), str(current[1] or ""))
        self._current_row = -1
        for index, item in enumerate(self._songs):
            # 每首前面带序号：点第几首就是列表第几首，三千多首也能对得上位置
            row = QListWidgetItem(f"{index + 1}. {item.get('name') or ''}")
            row.setData(Qt.UserRole, item)
            row.setIcon(self._placeholder_icon())
            # 正在播的那首标出来，否则几千首里根本不知道放到哪了
            same = (cur_id and str(item.get("id") or "") == cur_id) or (
                not cur_id and cur_name and item.get("name") == cur_name)
            if same:
                row.setText(f"{index + 1}. {item.get('name') or ''}    · 正在播")
                row.setForeground(QColor(theme.accent_text(state.ACCENT, state.RESOLVED)))
                self._current_row = index
            self.list.addItem(row)
        self.list.setFixedHeight(456)   # 每行实测 57px，整 8 行，别在底部露半行
        # 顶部留一点缝：第一行原来紧贴搜索框，点上沿容易点到搜索框里，
        # 第一首（比如《1》）就特别容易「选不中」（2026-11-10 用户反馈）
        self.list.setStyleSheet("QListWidget{padding-top:6px;}")
        self.list.itemClicked.connect(self._pick)
        self.list.verticalScrollBar().valueChanged.connect(self._load_visible)
        layout.addWidget(self.list)
        cancel = QPushButton("关闭")
        cancel.setObjectName("cancel")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._drain)
        self._timer.start(60)
        QTimer.singleShot(80, self._load_visible)
        # 打开列表停在最上面（第 1 首）：想从头翻歌单的人不该被自动拉走；
        # 要跳到正在播的那首，点搜索框右边的「定位当前」（2026-11-10 用户要求）

    def _scroll_to_current(self):
        """滚到正在播放的那首：只由「定位当前」按钮触发，打开列表时不自动做。"""
        row = int(getattr(self, "_current_row", -1))
        if row < 0 or row >= self.list.count():
            return
        item = self.list.item(row)
        if item is None or item.isHidden():
            return
        from PySide6.QtWidgets import QAbstractItemView
        self.list.scrollToItem(item, QAbstractItemView.PositionAtCenter)
        self.list.setCurrentItem(item)

    def _filter_songs(self, text: str) -> None:
        """按歌名过滤：只隐藏行，不动数据，点选和封面加载照旧按下标走。"""
        needle = str(text or "").strip().lower()
        for index in range(self.list.count()):
            item = self.list.item(index)
            if item is None:
                continue
            name = str((item.data(Qt.UserRole) or {}).get("name") or "").lower()
            item.setHidden(bool(needle) and needle not in name)

    def _cover_pixmap(self, data):
        from lib.cover import thumb_pixmap
        return thumb_pixmap(data)

    def _theme_restyled(self) -> None:
        """主题变化时重建占位图并刷新列表当前项的颜色。"""
        self._ph_icon = None
        if getattr(self, "list", None) is None:
            return
        self._refresh_placeholder_icons()
        if getattr(self, "_current_row", -1) >= 0:
            item = self.list.item(self._current_row)
            if item is not None:
                item.setForeground(QColor(theme.accent_text(state.ACCENT, state.RESOLVED)))

    def _refresh_placeholder_icons(self) -> None:
        """未加载出真实封面的行换成当前主题的占位图；已加载的行不动。"""
        icon = None
        for index in range(self.list.count()):
            if index in self._cover_cache:
                continue
            item = self.list.item(index)
            if item is None:
                continue
            if icon is None:
                icon = self._placeholder_icon()
            item.setIcon(icon)

    def _placeholder_icon(self):
        """还没加载出来的封面，先用浅灰占位图顶着，别让行看起来缺一块。"""
        from PySide6.QtGui import QColor, QFont

        if getattr(self, "_ph_icon", None) is not None:
            return self._ph_icon
        side = 40
        pix = QPixmap(side, side)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(0, 0, side, side, 8, 8)
        palette = self.tokens()
        painter.fillPath(path, QColor(palette["disabled_bg"]))
        painter.setPen(QColor(palette["faint"]))
        font = QFont("Microsoft YaHei", 13)
        painter.setFont(font)
        painter.drawText(pix.rect(), Qt.AlignCenter, "♪")
        painter.end()
        self._ph_icon = QIcon(pix)
        return self._ph_icon

    def _load_visible(self):

        first = self.list.indexAt(self.list.rect().topLeft())
        top = max(0, first.row() - 2) if first.isValid() else 0
        bottom = min(len(self._songs), top + 14)
        for index in range(top, bottom):
            song = self._songs[index]
            url = song.get("cover") or ""
            if not url or index in self._cover_cache or index in self._pending:
                continue
            self._pending.add(index)

            queue_ = self._queue   # 只捕获队列：捕获 self 会让下载线程持有对话框，线程结束
            def work(i=index, u=url, q=queue_):   # 时在子线程里释放最后一个引用，Qt 就在子线程
                import urllib.request  # 析构带定时器的窗口（Timers cannot be stopped
                try:                              # from another thread），直接访问冲突崩溃
                    with urllib.request.urlopen(u, timeout=6) as resp:
                        q.put((i, resp.read()))
                except Exception:  # noqa: BLE001 - 图片下载失败就放弃这一张
                    q.put((i, None))

            threading.Thread(target=work, daemon=True).start()

    def _drain(self):
        drained = 0
        while drained < 8:
            try:
                index, data = self._queue.get_nowait()
            except Exception:  # noqa: BLE001 - 队列里没有东西就继续下一轮
                break
            self._pending.discard(index)
            if not data:
                continue
            from lib.cover import is_flat_image
            if is_flat_image(data):      # 纯色占位图（网易云缺封面）不贴
                drained += 1
                continue
            pix = self._cover_pixmap(data)
            if pix is None:
                continue
            self._cover_cache[index] = pix
            item = self.list.item(index)
            if item is not None:
                item.setIcon(QIcon(pix))
            drained += 1

    def _item_data(self, item):
        """取这一行对应的歌；数据丢了就按行号从原列表兜底。"""
        data = item.data(Qt.UserRole)
        if isinstance(data, dict) and data.get("name"):
            return data
        row = self.list.row(item)
        if 0 <= row < len(self._songs):
            return dict(self._songs[row])
        return {}

    def _pick(self, item):
        data = self._item_data(item)
        if not data:
            return
        self.picked = data
        self.accept()


class CookieDialog(ThemeAwareDialog):
    """登录网易云：手机扫码（推荐），或者粘 cookie。

    扫码 2026-11-06 删过一次（当时反馈「二维码经常出问题，之前就没成功过」）。
    2026-11-12 重做，把当时的坑堵上：过期/失败都有明确提示、成功前先用
    `/login/status` 验真、验不过就明说失败，不再静默卡住。手填 cookie 一直保留。

    登录成功后由调用方 `_login_then_pick()` 接着弹歌单选择——用户不用填歌单 ID。
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("登录网易云")
        self.setFixedWidth(420)
        self.cookie = ""
        self.logged_in = False
        self.nickname = ""
        # 扫码登录的状态：worker 线程只往队列里塞结果，QTimer 在主线程取。
        # 绝不让线程捕获 self —— 子线程析构带定时器的窗口会直接崩（本文件 204 行有前车之鉴）。
        import queue as _queue

        self._qr_queue = _queue.Queue()
        self._qr_key = ""
        self._qr_busy = False
        self._qr_timer = QTimer(self)
        self._qr_timer.setInterval(1500)
        self._qr_timer.timeout.connect(self._qr_tick)
        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)
        layout.addLayout(dialog_header(self, "登录网易云", "手机扫码或粘贴 Cookie"))
        hint = QLabel("用手机网易云扫下面这张码。登录之后点歌才放得出来，\n"
                      "背景歌单也才能读——不登录只能听到试听片段。")
        hint.setObjectName("desc")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        # ---- 扫码（推荐）----
        self.qr_btn = QPushButton("扫码登录（推荐）")
        self.qr_btn.clicked.connect(self._qr_start)
        layout.addWidget(self.qr_btn)
        self.qr_image = QLabel()
        self.qr_image.setFixedWidth(180)
        self.qr_image.setFixedHeight(0)   # 没扫码之前不占地方（hide() 不会让布局收缩）
        self.qr_image.setAlignment(Qt.AlignCenter)
        self.qr_image.setStyleSheet(
            f"background:{qr_backdrop()};border:1px solid "
            f"{theme.palette(state.RESOLVED, state.ACCENT)['border']};border-radius:10px;")
        layout.addWidget(self.qr_image, 0, Qt.AlignHCenter)
        self.qr_image.hide()          # 加进布局之后再藏，否则 show() 时又会被拉出来占 180px
        self.qr_state = QLabel("")
        self.qr_state.setObjectName("h")
        self.qr_state.setWordWrap(True)
        self.qr_state.setAlignment(Qt.AlignCenter)
        layout.addWidget(self.qr_state)
        self.qr_state.hide()          # 没扫码之前连这行也不占位
        split = QLabel("—— 或者手动粘 cookie ——")
        split.setObjectName("h")
        split.setAlignment(Qt.AlignCenter)
        layout.addWidget(split)
        self.edit = QPlainTextEdit()
        self.edit.setPlaceholderText("MUSIC_U=...; __csrf=...;")
        self.edit.setFixedHeight(96)
        layout.addWidget(self.edit)
        paste = QPushButton("从剪贴板粘贴")
        paste.clicked.connect(self._paste_clipboard)
        layout.addWidget(paste)
        self.warn = QLabel("")
        self.warn.setObjectName("warn")
        self.warn.setWordWrap(True)
        self.warn.setVisible(False)
        layout.addWidget(self.warn)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        cancel = QPushButton("取消")
        cancel.clicked.connect(self.reject)
        ok = QPushButton("登录")
        ok.setObjectName("ok")
        ok.clicked.connect(self._accept)
        buttons.addWidget(cancel, 1)
        buttons.addWidget(ok, 1)
        layout.addLayout(buttons)

    # ---------------------------------------------------------------- 扫码登录
    def _qr_say(self, text: str) -> None:
        """状态行：有话说才显示。空着就藏起来，不让布局留一块莫名空白。"""
        self.qr_state.setText(text)
        self.qr_state.setVisible(bool(text))

    def _qr_start(self) -> None:
        """向网易云要一张二维码，然后开始轮询扫码结果。"""

        self._qr_stop()
        self.qr_btn.setEnabled(False)
        self._qr_say("正在向网易云要二维码…")
        self.warn.setVisible(False)
        box = self._qr_queue

        def work():
            from lib import netease_qr
            try:
                if not netease_qr.available():
                    box.put(("fatal", "网易云接口（3003）没在跑：先到「设置 → 依赖路径」把它启动起来。"))
                    return
                box.put(("started", netease_qr.start()))
            except Exception as error:  # noqa: BLE001 - 失败要翻译成一句人话
                box.put(("fatal", str(error)))

        threading.Thread(target=work, daemon=True).start()
        self._qr_timer.start()

    def _qr_tick(self) -> None:
        """主线程取结果；取完再决定要不要发下一轮查询。"""

        while True:
            try:
                kind, payload = self._qr_queue.get_nowait()
            except Exception:  # noqa: BLE001 - 队列空就继续往下走
                break
            if kind == "fatal":
                self._qr_stop()
                self.qr_btn.setEnabled(True)
                self.qr_image.setVisible(False)
                self._qr_say("")
                self._warn(str(payload))
            elif kind == "started":
                self._qr_key = str(payload.get("key") or "")
                image = payload.get("image") or b""
                pixmap = QPixmap()
                if image and pixmap.loadFromData(image):
                    self.qr_image.setPixmap(
                        pixmap.scaled(180, 180, Qt.KeepAspectRatio, Qt.SmoothTransformation))
                self.qr_image.setFixedHeight(180 if image else 0)
                self.qr_image.setVisible(bool(image))
                self._qr_say("用手机网易云扫上面这张码")
                self.qr_btn.setEnabled(True)
            elif kind == "check":
                self._qr_busy = False
                state_ = payload.get("state")
                if state_ == "wait":
                    self._qr_errors = 0
                    self._qr_say("等扫码…")
                elif state_ == "scanned":
                    self._qr_errors = 0
                    self._qr_say("已扫码，请在手机上点确认")
                elif state_ == "expired":
                    self._qr_key = ""
                    self._qr_say("二维码过期了，点「换一张」重新要一张")
                    self.qr_btn.setText("换一张")
                    self.qr_btn.setEnabled(True)
                elif state_ == "ok":
                    self._qr_key = ""
                    self._qr_say("扫码成功，正在确认登录态…")
                    self._qr_verify(str(payload.get("cookie") or ""))
                else:
                    # 2026-11-12 用户实测：已经扫到码了，某一次 check 突然 404，
                    # 整个流程就断了。网易云接口重启/端口交接的那一两秒会这样，
                    # 属于瞬时抖动——连错 5 次才判定真失败。
                    self._qr_errors = getattr(self, "_qr_errors", 0) + 1
                    if self._qr_errors < 5:
                        self._qr_say(
                            f"接口抖动，正在重试…（{self._qr_errors}/5）")
                    else:
                        self._qr_stop()
                        self.qr_btn.setEnabled(True)
                        self._warn(str(payload.get("message") or "扫码失败"))
            elif kind == "verified":
                self._qr_stop()
                if payload.get("ok"):
                    self.cookie = str(payload.get("cookie") or "")
                    self.edit.setPlainText(self.cookie)
                    self._qr_say("已登录：" + str(payload.get("nickname") or ""))
                    self.accept()
                else:
                    self.qr_btn.setEnabled(True)
                    self._warn("扫码完成，但这个 cookie 验不过：" + str(payload.get("reason") or ""))

        if not self._qr_key or self._qr_busy:
            return
        self._qr_busy = True
        key = self._qr_key
        box = self._qr_queue

        def work():
            from lib import netease_qr
            try:
                box.put(("check", netease_qr.check(key)))
            except Exception as error:  # noqa: BLE001 - 网络抖动下一轮再试
                box.put(("check", {"state": "error", "message": str(error), "cookie": ""}))

        threading.Thread(target=work, daemon=True).start()

    def _qr_verify(self, cookie: str) -> None:
        """拿到 cookie 先问一次登录态：验过才接受，验不过就明说。"""

        if not cookie:
            self._qr_stop()
            self.qr_btn.setEnabled(True)
            self._warn("扫码成功了但接口没给 cookie，改用手动粘贴吧。")
            return
        box = self._qr_queue

        def work():
            from lib import netease_qr
            try:
                info = netease_qr.account(cookie)
            except Exception as error:  # noqa: BLE001
                info = {"ok": False, "reason": str(error), "nickname": ""}
            box.put(("verified", {
                "ok": bool(info.get("ok")),
                "cookie": cookie,
                "nickname": info.get("nickname") or "",
                "reason": info.get("reason") or "",
            }))

        threading.Thread(target=work, daemon=True).start()
        self._qr_timer.start()

    def _qr_stop(self) -> None:
        self._qr_timer.stop()
        self._qr_key = ""
        self._qr_busy = False

    def _theme_restyled(self) -> None:
        """二维码永远白底，只换外框颜色；暗色下也不能变黑导致扫不出来。"""
        if getattr(self, "qr_image", None) is not None:
            palette = theme.palette(state.RESOLVED, state.ACCENT)
            self.qr_image.setStyleSheet(
                f"background:{qr_backdrop()};border:1px solid {palette['border']};"
                "border-radius:10px;")

    def _paste_clipboard(self) -> None:
        text = QApplication.clipboard().text() or ""
        if text.strip():
            self.edit.setPlainText(text.strip())
            self.warn.setVisible(False)

    def _accept(self):
        cookie = self.edit.toPlainText().strip()
        if not cookie:
            self._warn("先把 cookie 粘进来。")
            return
        if "MUSIC_U" in cookie:
            pass                       # 整段 cookie，直接用
        elif "=" not in cookie and ";" not in cookie and len(cookie) >= 32:
            # 只粘了值（网易云那串十六进制）：当成 MUSIC_U 拼起来
            cookie = "MUSIC_U=" + cookie
        else:
            self._warn("认不出这段：要么整段 cookie，要么直接把 MUSIC_U 那串值粘回来。")
            return
        self.cookie = cookie
        self.accept()

    def _warn(self, message: str) -> None:
        self.warn.setText(message)
        self.warn.setVisible(True)


class PlaylistDialog(ThemeAwareDialog):
    """我的歌单列表：带封面缩略图，点一个就用。"""

    def __init__(self, parent, items, current_id=""):
        super().__init__(parent)
        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setWindowTitle("选择背景歌单")
        self.setFixedWidth(400)
        self.selected = None
        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        layout.addLayout(dialog_header(self, "选择背景歌单", f"共 {len(items)} 个歌单"))
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setStyleSheet("QScrollArea{background:transparent;border:none;}"
                             "QScrollArea > QWidget > QWidget{background:transparent;}")
        # 高度取整行数：400 会露出半行，底部像被切掉一截
        scroll.setFixedHeight(440)   # 8 行 + 上下各 4px 余量，最后一行不贴着边
        holder = QWidget()
        holder_layout = QVBoxLayout(holder)
        holder_layout.setContentsMargins(0, 4, 0, 4)
        holder_layout.setSpacing(2)
        self._rows = []
        for item in items:
            row = _PickRow(f"{item['name']}    {item['count']} 首", item.get("cover") or "",
                           current=bool(current_id) and str(item.get("id") or "") == str(current_id))
            row.clicked.connect(lambda it=item: self._pick(it))
            self._rows.append(row)
            holder_layout.addWidget(row)
        holder_layout.addStretch(1)
        scroll.setWidget(holder)
        layout.addWidget(scroll)
        cancel = QPushButton("取消")
        cancel.setObjectName("cancel")
        cancel.clicked.connect(self.reject)
        layout.addWidget(cancel)
        self._start_thumbs()

    def _start_thumbs(self):
        import queue as _queue

        self._thumb_queue = _queue.Queue()
        self._thumb_stop = threading.Event()
        # 线程里只处理「下标 + URL 字符串」，绝不持有控件或对话框：
        # 线程结束如果释放掉最后一个控件引用，Qt 会在子线程里析构窗口，直接崩溃。
        targets = []
        for index, row in enumerate(self._rows):
            try:
                targets.append((index, str(row.cover or "")))
            except Exception:  # noqa: BLE001, S112 - 某一行没有封面就跳过
                continue

        queue_ = self._thumb_queue
        stop_ = self._thumb_stop

        def worker(q=queue_, stop=stop_):
            import urllib.request
            for index, cover in targets:
                if stop.is_set():
                    return
                if not cover:
                    continue
                try:
                    with urllib.request.urlopen(cover, timeout=6) as resp:
                        data = resp.read()
                except Exception:  # noqa: BLE001, S112 - 歌词/封面接口读不到就跳过
                    continue
                if stop.is_set():
                    return
                q.put((index, data))

        threading.Thread(target=worker, daemon=True).start()
        self._thumb_timer = QTimer(self)
        self._thumb_timer.timeout.connect(self._drain_thumbs)
        self._thumb_timer.start(60)

    def _drain_thumbs(self):
        from PySide6.QtGui import QPixmap
        drained = 0
        while drained < 6:
            if getattr(self, "_thumb_stop", None) is not None and self._thumb_stop.is_set():
                break
            try:
                index, data = self._thumb_queue.get_nowait()
            except Exception:  # noqa: BLE001 - 缩略图队列空就继续
                break
            rows = getattr(self, "_rows", ())
            if not (0 <= int(index) < len(rows)):
                continue
            from lib.cover import is_flat_image
            if is_flat_image(data):
                drained += 1
                continue
            pix = QPixmap()
            if pix.loadFromData(data):
                rows[int(index)].set_cover(pix)
            drained += 1

    def _theme_restyled(self) -> None:
        """主题变化时刷新每行缩略图底与当前项文字。"""
        for row in getattr(self, "_rows", ()):
            row.restyle()

    def done(self, result):
        if getattr(self, "_thumb_stop", None) is not None:
            self._thumb_stop.set()   # 关窗立刻让下载线程停手
        super().done(result)

    def _pick(self, item):
        self.selected = item
        self.accept()


class SaveDialog(ThemeAwareDialog):
    """保存结果卡片：一眼看清每项状态，不用系统消息框。"""

    def __init__(self, parent, ok: bool, rows, message: str = ""):
        super().__init__(parent)
        self.setWindowTitle("保存成功" if ok else "保存失败")
        self.setFixedWidth(340)
        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(8)
        layout.addLayout(dialog_header(self, "保存成功" if ok else "保存失败"))
        if message:
            hint = QLabel(message)
            hint.setObjectName("k")
            hint.setWordWrap(True)
            layout.addWidget(hint)
        for name, value in rows:
            row = QHBoxLayout()
            key = QLabel(name)
            key.setObjectName("k")
            row.addWidget(key)
            row.addStretch(1)
            val = QLabel(value)
            val.setObjectName("on" if value in ("开", "已开") else "off")
            row.addWidget(val)
            layout.addLayout(row)
        ok_button = QPushButton("好")
        ok_button.clicked.connect(self.accept)
        layout.addSpacing(4)
        layout.addWidget(ok_button)
        self.adjustSize()


class ThemeDialog(ThemeAwareDialog):
    """主题设置：外观模式 / 强调色与字体 / 悬浮窗与封面。"""

    def __init__(self, parent, accent, alpha, chat_font, cover_mode, float_bg="card",
                 follow_cover=False, appearance=None):
        super().__init__(parent, title="主题设置")
        self._follow_cover = bool(follow_cover)
        self.setWindowIcon(_desktop_icon())
        self.setWindowTitle("主题设置")
        self.setFixedWidth(520)
        self.result = None
        self._accent = accent
        self._appearance = str(appearance or theme.appearance())
        if self._appearance not in theme.APPEARANCES:
            self._appearance = "system"

        lay = QVBoxLayout(self)
        lay.setContentsMargins(20, 18, 20, 18)
        lay.setSpacing(12)
        lay.addLayout(dialog_header(self, "主题设置", "外观模式、强调色与字体、悬浮窗与封面"))

        def add_row(grid, row_index, title, widget, value_label=None):
            label = QLabel(title)
            label.setFixedWidth(100)
            label.setFixedHeight(34)
            label.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)
            grid.addWidget(label, row_index, 0)
            grid.addWidget(widget, row_index, 1)
            if value_label is not None:
                grid.addWidget(value_label, row_index, 2)

        def make_slider(low, high, value):
            slider = QSlider(Qt.Horizontal)
            slider.setRange(low, high)
            slider.setValue(value)
            slider.setFixedHeight(34)
            number = QLabel(str(value))
            number.setFixedWidth(44)
            number.setFixedHeight(34)
            number.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            slider.valueChanged.connect(lambda v, n=number: n.setText(str(v)))
            return slider, number

        # ---- 外观模式 ----
        mode_card, mode_grid = make_card("外观模式", "月之亮面 / 月之暗面 / 跟随系统")
        self.appearance = NoWheelCombo()
        for key, title in (("light", "月之亮面"), ("dark", "月之暗面"),
                           ("system", "跟随系统")):
            self.appearance.addItem(title, key)
        install_rounded_popup(self.appearance)
        index = self.appearance.findData(self._appearance)
        self.appearance.setCurrentIndex(index if index >= 0 else 2)
        self.appearance.setFixedHeight(32)
        add_row(mode_grid, 0, "外观模式", self.appearance)
        lay.addWidget(mode_card)

        # ---- 强调色与字体 ----
        color_card, color_grid = make_card("强调色与字体", "主题色、卡片透明度、对话字号")

        dots = QWidget()
        dot_row = QHBoxLayout(dots)
        dot_row.setContentsMargins(0, 0, 0, 0)
        dot_row.setSpacing(4)
        self._dots = []
        for name, color in THEME_COLORS.items():
            dot = QPushButton("")
            dot.setFixedSize(20, 20)
            dot.setCursor(Qt.PointingHandCursor)
            dot.setToolTip(name)
            dot.clicked.connect(lambda _=False, c=color: self._pick(c))
            self._dots.append((color, dot))
            dot_row.addWidget(dot)
        dot_row.addStretch(1)
        add_row(color_grid, 0, "主题颜色", dots)

        follow_box = QWidget()
        follow_row = QHBoxLayout(follow_box)
        follow_row.setContentsMargins(0, 0, 0, 0)
        follow_row.setSpacing(8)
        self._follow = ToggleSwitch(bool(self._follow_cover))
        follow_row.addWidget(self._follow)
        follow_hint = QLabel("跟着歌曲封面的主色换")
        follow_hint.setObjectName("desc")
        follow_row.addWidget(follow_hint)
        follow_row.addStretch(1)
        add_row(color_grid, 1, "封面换色", follow_box)

        def _sync_follow() -> None:
            """封面换色开着时，主题颜色由封面决定，色点锁灰不可点。"""
            follow_on = bool(self._follow.isChecked())
            for color, dot in self._dots:
                dot.setEnabled(not follow_on)
                if follow_on:
                    self._paint_dot(dot, "")
                else:
                    self._paint_dot(dot, color)
            dots.setToolTip("封面换色开着，主题色跟着封面走；关掉它才能手动选"
                            if follow_on else "")

        self._follow._on_change = lambda _on: _sync_follow()

        self.alpha_slider, alpha_value = make_slider(40, 255, alpha)
        add_row(color_grid, 2, "卡片不透明度", self.alpha_slider, alpha_value)
        self.font_slider, font_value = make_slider(9, 20, int(chat_font))
        add_row(color_grid, 3, "对话字号", self.font_slider, font_value)
        lay.addWidget(color_card)

        # ---- 悬浮窗与封面 ----
        float_card, float_grid = make_card(
            "悬浮窗与封面", "背景图、封面样式与悬浮窗四种模式")

        bg_box = QWidget()
        bg_row = QHBoxLayout(bg_box)
        bg_row.setContentsMargins(0, 0, 0, 0)
        bg_row.setSpacing(8)
        self.bg_btn = QPushButton("选择图片")
        self.bg_btn.setFixedSize(96, 32)
        self.bg_btn.clicked.connect(self._pick_bg)
        bg_row.addWidget(self.bg_btn)
        self.clear_btn = QPushButton("清除")
        self.clear_btn.setFixedSize(96, 32)
        self.clear_btn.clicked.connect(self._clear_bg)
        bg_row.addWidget(self.clear_btn)
        bg_row.addStretch(1)
        add_row(float_grid, 0, "背景图", bg_box)
        self._bg = str(state.BG_IMAGE or "")

        cover_box = QWidget()
        cover_row = QHBoxLayout(cover_box)
        cover_row.setContentsMargins(0, 0, 0, 0)
        cover_row.setSpacing(8)
        self._cover = cover_mode
        self._cover_buttons = {}
        for key, title in (("square", "方形"), ("vinyl", "唱片")):
            button = QPushButton(title)
            button.setCheckable(True)
            button.setChecked(cover_mode == key)
            button.setFixedSize(96, 32)
            button.clicked.connect(lambda _=False, k=key: self._pick_cover(k))
            self._cover_buttons[key] = button
            cover_row.addWidget(button)
        cover_row.addStretch(1)
        add_row(float_grid, 1, "封面样式", cover_box)

        # 悬浮窗背景：播放器悬浮和文字悬浮共用这一份，改完两边 1 秒内跟着换
        float_box = QWidget()
        float_row = QHBoxLayout(float_box)
        float_row.setContentsMargins(0, 0, 0, 0)
        float_row.setSpacing(6)
        self._float_bg = float_bg if float_bg in ("card", "ghost", "green", "black") else "card"
        self._float_buttons = {}
        for key, title in (("card", "卡片"), ("ghost", "透明"),
                           ("green", "绿幕"), ("black", "黑幕")):
            button = QPushButton(title)
            button.setCheckable(True)
            button.setChecked(self._float_bg == key)
            button.setMinimumWidth(0)
            button.setFixedHeight(32)
            button.clicked.connect(lambda _=False, k=key: self._pick_float_bg(k))
            self._float_buttons[key] = button
            float_row.addWidget(button, 1)
        float_row.addStretch(1)
        add_row(float_grid, 2, "悬浮窗背景", float_box)

        # 悬浮窗背景透明度：两个悬浮窗共用 float_style.opacity 一个旋钮，同一条代码路径
        # 注意：QSlider 顶部已导入，这里不能再局部 import——会让同函数里的闭包 make_slider
        # 把 QSlider 当未赋值局部变量，构造 ThemeDialog 直接 NameError（主题按钮打不开的根因）。
        # float_style 顶部没有，这里局部导入是安全的（没有闭包引用它）。
        from lib import float_style
        op_box = QWidget()
        op_row = QHBoxLayout(op_box)
        op_row.setContentsMargins(0, 0, 0, 0)
        op_row.setSpacing(8)
        self._op_slider = QSlider(Qt.Horizontal)
        self._op_slider.setRange(0, 100)
        self._op_slider.setValue(float_style.read_opacity())
        self._op_slider.setFixedHeight(30)
        self._op_label = QLabel(str(float_style.read_opacity()))
        self._op_label.setFixedWidth(44)
        self._op_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._op_slider.valueChanged.connect(lambda v: self._op_label.setText(str(v)))
        op_row.addWidget(self._op_slider)
        op_row.addWidget(self._op_label)
        add_row(float_grid, 3, "背景透明度", op_box)
        # 绿幕/黑幕是纯色键控底，透明度对它们没意义：禁用并淡化（同点歌费用）
        self._op_widgets = (self._op_slider, self._op_label)
        lay.addWidget(float_card)

        lay.addStretch(1)
        buttons = QHBoxLayout()
        buttons.setSpacing(10)
        buttons.addStretch(1)
        cancel = standard_button("取消", width=90)
        cancel.clicked.connect(self.reject)
        ok = standard_button("保存", primary=True, width=90)
        ok.clicked.connect(self._accept)
        buttons.addWidget(cancel)
        buttons.addWidget(ok)
        lay.addLayout(buttons)

        self._sync_follow_state = _sync_follow
        _sync_follow()
        self._sync_opacity_enabled()

    def restyle(self) -> None:
        super().restyle()
        sync_follow = getattr(self, "_sync_follow_state", None)
        if callable(sync_follow):
            sync_follow()
        else:
            for color, dot in getattr(self, "_dots", []):
                if dot.isEnabled():
                    self._paint_dot(dot, color)
        self._sync_opacity_enabled()

    def _paint_dot(self, dot, color: str) -> None:
        palette = self.tokens()
        if color:
            border = palette["text"] if color == self._accent else palette["card"]
            dot.setStyleSheet(
                f"QPushButton{{background:{color};border:2px solid {border};"
                "border-radius:10px;height:16px;min-height:16px;min-width:16px;"
                "max-height:16px;max-width:16px;padding:0;}")
        else:
            dot.setStyleSheet(
                "QPushButton{background:transparent;border:2px solid "
                f"{palette['disabled_bg']};border-radius:10px;height:16px;"
                "min-height:16px;min-width:16px;max-height:16px;max-width:16px;"
                "padding:0;}")

    def _pick(self, color):
        self._accent = color
        for value, dot in self._dots:
            self._paint_dot(dot, value)

    def _pick_bg(self):
        path, _ = QFileDialog.getOpenFileName(self, "选择背景图", "",
                                              "图片 (*.png *.jpg *.jpeg *.webp *.bmp)")
        if path:
            self._bg = path

    def _clear_bg(self):
        self._bg = ""

    def _pick_cover(self, key):
        self._cover = key
        for name, button in self._cover_buttons.items():
            button.setChecked(name == key)

    def _pick_float_bg(self, key):
        self._float_bg = key
        for name, button in self._float_buttons.items():
            button.setChecked(name == key)
        self._sync_opacity_enabled()

    def _sync_opacity_enabled(self):
        """只有卡片有底色可调；透明（不画底）、绿幕、黑幕都禁用并淡化滑杆。"""
        enabled = getattr(self, "_float_bg", "card") == "card"
        for widget in getattr(self, "_op_widgets", ()):
            widget.setEnabled(enabled)

    def _accept(self):
        self.result = {
            "accent": self._accent,
            "appearance": str(self.appearance.currentData() or self._appearance),
            "card_alpha": int(self.alpha_slider.value()),
            "chat_font": float(self.font_slider.value()),
            "bg_image": self._bg,
            "cover_mode": self._cover,
            "float_bg": self._float_bg,
            "float_opacity": int(self._op_slider.value()),
            "follow_cover": bool(self._follow.isChecked()),
        }
        self.accept()


USAGE_SOURCE = {"astrbot": "AstrBot", "direct": "直连", "tts": "语音合成", "vision": "看图"}
USAGE_CHANNEL = {"mic": "麦克风", "live": "直播弹幕", "qq": "QQ"}


def usage_headline(summary: dict) -> dict:
    """顶部四个关键数字：今日花费 / 调用次数 / token / 缓存命中。

    返回结构而不是一句话：界面上要按「大数字 + 小标签」排版，拼成一行读起来像流水账。
    """
    cost = float(summary.get("cost") or 0.0)
    calls = int(summary.get("calls") or 0)
    tokens = int(summary.get("tokens") or 0)
    cached = int(summary.get("tok_cached") or 0)
    hit = (cached / tokens * 100.0) if tokens else 0.0
    return {"cost": f"¥{cost:.2f}", "calls": f"{calls:,}",
            "tokens": f"{tokens:,}", "hit": f"{hit:.0f}%"}


def usage_groups(summary: dict) -> list:
    """三个维度分组：[(标题, 一句话说明, [(名称, 次数, 金额)])]。

    来源 / 通道 / 模型是**同一批调用的三种切法**，每组次数加起来都等于总数。
    以前把它们平铺成一行行「来源 · X」，看起来像重复计数，也看不出在按什么分。
    """
    def _rows(entries, rename):
        rows = []
        for entry in entries or []:
            raw = str(entry.get("name") or "")
            rows.append((rename.get(raw, raw), int(entry.get("calls") or 0),
                         float(entry.get("cost") or 0.0)))
        return rows

    return [
        ("按来源", "谁发起的调用", _rows(summary.get("by_source"), USAGE_SOURCE)),
        ("按通道", "从哪个入口进来", _rows(summary.get("by_channel"), USAGE_CHANNEL)),
        ("按模型", "用的哪个模型", _rows(summary.get("by_model"), {})),
    ]


def usage_records(items: list) -> list:
    """最近几笔：[时间, 来源 / 通道, 输入 / 输出, 金额]。

    来源和通道都换成中文：表格里 `astrbot/live` 这种原文，用户得先猜是什么意思。
    """
    import time as _time

    rows = []
    for item in items or []:
        stamp = float(item.get("ts") or 0)
        when = _time.strftime("%H:%M:%S", _time.localtime(stamp)) if stamp else "--:--:--"
        source = USAGE_SOURCE.get(str(item.get("source") or ""), str(item.get("source") or ""))
        channel = USAGE_CHANNEL.get(str(item.get("channel") or ""), str(item.get("channel") or ""))
        where = f"{source} / {channel}" if source and channel else (source or channel)
        rows.append((when, where,
                     f"{int(item.get('tok_in') or 0)} / {int(item.get('tok_out') or 0)}",
                     f"¥{float(item.get('cost') or 0):.4f}"))
    return rows


class UsageDialog(ThemeAwareDialog):
    """记账明细：今日汇总 + 最近若干笔。只读，点刷新重新拉。"""

    def __init__(self, parent, summary: dict, items: list, on_refresh=None,
                 on_adjust=None):
        super().__init__(parent)
        self.setWindowTitle("记账明细")
        self.setFixedWidth(560)
        self._on_refresh = on_refresh
        self._on_adjust = on_adjust
        card = QFrame(self)
        card.setObjectName("card")
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(card)

        box = QVBoxLayout(card)
        box.setContentsMargins(16, 14, 16, 14)
        box.setSpacing(10)
        box.addLayout(dialog_header(self, "记账明细", "今日汇总与最近调用"))

        # 四个数字横排：大数字在上、小标签在下，比原来一句话里塞四个数字好读
        figures = usage_headline(summary)
        tiles = QHBoxLayout()
        tiles.setSpacing(18)
        for key, caption in (("cost", "今日花费"), ("calls", "调用次数"),
                             ("tokens", "token"), ("hit", "缓存命中")):
            block = QVBoxLayout()
            block.setSpacing(2)
            number = QLabel(figures[key])
            number.setObjectName("h")
            label = QLabel(caption)
            label.setObjectName("k")
            block.addWidget(number)
            block.addWidget(label)
            tiles.addLayout(block)
        tiles.addStretch(1)
        box.addLayout(tiles)

        cache_note = QLabel("命中缓存的部分按缓存价计费，命中率越高越省")
        cache_note.setObjectName("k")
        box.addWidget(cache_note)

        # 余额只支持 DeepSeek：模型换成别家时把原因写在明面上，别让人以为账没算出来
        balance_note = str((summary.get("balance") or {}).get("hint") or "")
        if balance_note:
            unsupported = QLabel(balance_note)
            unsupported.setObjectName("k")
            unsupported.setWordWrap(True)
            box.addWidget(unsupported)

        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet(
            f"background:{theme.palette(state.RESOLVED, state.ACCENT)['border']};")
        self._divider = divider
        box.addWidget(divider)

        # 三个维度分开，各自带一句「在按什么分」，避免看起来像重复计数
        for group_title, group_note, entries in usage_groups(summary):
            if not entries:
                continue
            head_line = QHBoxLayout()
            name_label = QLabel(group_title)
            name_label.setObjectName("g")
            note_label = QLabel(group_note)
            note_label.setObjectName("k")
            head_line.addWidget(name_label)
            head_line.addWidget(note_label)
            head_line.addStretch(1)
            box.addLayout(head_line)
            grid = QGridLayout()
            grid.setContentsMargins(0, 0, 0, 0)
            grid.setHorizontalSpacing(8)
            grid.setVerticalSpacing(4)
            grid.setColumnMinimumWidth(0, 150)
            grid.setColumnMinimumWidth(1, 84)
            grid.setColumnStretch(2, 1)
            for row, (name, calls, cost) in enumerate(entries):
                name_cell = QLabel(name)
                name_cell.setObjectName("v")
                calls_cell = QLabel(f"{calls:,} 次")
                calls_cell.setObjectName("k")
                calls_cell.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                cost_cell = QLabel(f"¥{cost:.3f}")
                cost_cell.setObjectName("v")
                cost_cell.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
                grid.addWidget(name_cell, row, 0)
                grid.addWidget(calls_cell, row, 1)
                grid.addWidget(cost_cell, row, 2)
            box.addLayout(grid)

        hint = QLabel("最近几笔")
        hint.setObjectName("g")
        box.addWidget(hint)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setFixedHeight(210)
        holder = QWidget()
        holder_layout = QGridLayout(holder)
        holder_layout.setContentsMargins(0, 0, 0, 0)
        holder_layout.setHorizontalSpacing(8)
        holder_layout.setVerticalSpacing(4)
        holder_layout.setColumnMinimumWidth(0, 62)
        holder_layout.setColumnMinimumWidth(1, 118)
        holder_layout.setColumnMinimumWidth(2, 92)
        holder_layout.setColumnStretch(3, 1)
        headers = (("时间", 0), ("来源 / 通道", 1), ("输入 / 输出", 2), ("金额", 3))
        for text_value, column in headers:
            head_cell = QLabel(text_value)
            head_cell.setObjectName("k")
            if column >= 2:
                head_cell.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            holder_layout.addWidget(head_cell, 0, column)
        for row, (when, where, tokens, cost) in enumerate(usage_records(items), start=1):
            when_cell = QLabel(when)
            when_cell.setObjectName("k")
            where_cell = QLabel(where)
            where_cell.setObjectName("k")
            tokens_cell = QLabel(tokens)
            tokens_cell.setObjectName("v")
            tokens_cell.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            cost_cell = QLabel(cost)
            cost_cell.setObjectName("v")
            cost_cell.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            holder_layout.addWidget(when_cell, row, 0)
            holder_layout.addWidget(where_cell, row, 1)
            holder_layout.addWidget(tokens_cell, row, 2)
            holder_layout.addWidget(cost_cell, row, 3)
        holder_layout.setRowStretch(len(usage_records(items)) + 1, 1)
        scroll.setWidget(holder)
        box.addWidget(scroll)

        if callable(on_adjust):
            # 校正余额：充值、赠金或者接口读不到时，把真实余额写进去（只改余额，不改消费）
            adjust_line = QHBoxLayout()
            adjust_line.setSpacing(8)
            tip = QLabel("手动校正余额")
            tip.setObjectName("k")
            adjust_line.addWidget(tip)
            from PySide6.QtWidgets import QLineEdit

            self.adjust_input = QLineEdit()
            self.adjust_input.setPlaceholderText("填当前真实余额，如 84.87")
            self.adjust_input.setFixedHeight(30)
            adjust_line.addWidget(self.adjust_input, 1)
            save = QPushButton("保存")
            save.setObjectName("u")
            save.setFixedWidth(72)
            save.clicked.connect(self._save_adjust)
            adjust_line.addWidget(save)
            box.addLayout(adjust_line)
            adjust_note = QLabel("只改余额，不改已记账的消费；充值或接口读不到时用")
            adjust_note.setObjectName("k")
            box.addWidget(adjust_note)

        buttons = QHBoxLayout()
        buttons.setSpacing(8)
        buttons.addStretch(1)
        refresh = QPushButton("刷新")
        refresh.setObjectName("u")
        refresh.setFixedWidth(88)
        refresh.clicked.connect(self._refresh)
        buttons.addWidget(refresh)
        close = QPushButton("关闭")
        close.setObjectName("u")
        close.setFixedWidth(88)
        close.clicked.connect(self.close)
        buttons.addWidget(close)
        box.addLayout(buttons)

    def _theme_restyled(self) -> None:
        if getattr(self, "_divider", None) is not None:
            self._divider.setStyleSheet(
                f"background:{theme.palette(state.RESOLVED, state.ACCENT)['border']};")

    def _save_adjust(self) -> None:
        """把输入框里的数字交给上层去写快照；写成功就关窗，失败在输入框标红。"""
        text = self.adjust_input.text().strip()
        danger = theme.palette(state.RESOLVED, state.ACCENT)["danger"]
        try:
            value = float(text)
        except ValueError:
            self.adjust_input.setStyleSheet(
                f"border:1px solid {danger};border-radius:8px;")
            return
        if not callable(self._on_adjust):
            return
        try:
            self._on_adjust(value)
        except Exception:  # noqa: BLE001 - 写失败就留着窗口让人重试
            self.adjust_input.setStyleSheet(
                f"border:1px solid {danger};border-radius:8px;")
            return
        self.close()

    def _refresh(self) -> None:
        """刷新：交给上层重新拉数据，然后关掉自己（再打开就是新数据）。"""
        if callable(self._on_refresh):
            self._on_refresh()
        self.close()


from console_wizard import SetupWizardDialog  # noqa: F401
