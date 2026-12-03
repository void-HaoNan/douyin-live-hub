"""置顶开关的统一实现：同一个图钉素材 + 同一套 SetWindowPos 逻辑。

控制台 TitleBar、播放器悬浮、对话悬浮三处都用这里，避免各写一套出 bug。
置顶不用 setWindowFlags（会重建窗口、界面闪），用 Win32 SetWindowPos 改 Z 序，
和控制台 _toggle_pin 原来是同一招。
"""
from __future__ import annotations

import os

from lib import apppaths

ICON_DIR = os.path.join(apppaths.res_dir(), "assets", "icons")


def svg_pixmap(name: str, color: str = "#6e6e73", size: int = 16):
    """assets/icons 下那套 SVG（阿里 Ant Design，MIT）渲染成 QPixmap 并染色。"""
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QPainter, QPixmap
    from PySide6.QtSvg import QSvgRenderer
    import re

    path = os.path.join(ICON_DIR, name + ".svg")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            markup = handle.read()
    except Exception:
        return QPixmap()
    markup = re.sub(r'fill="(?!none)[^"]*"', 'fill="%s"' % color, markup)
    markup = re.sub(r'stroke="(?!none)[^"]*"', 'stroke="%s"' % color, markup)
    if "fill=" not in markup.split("<path")[0]:
        markup = markup.replace("<svg ", '<svg fill="%s" ' % color, 1)
    renderer = QSvgRenderer(QByteArray(markup.encode("utf-8")))
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return pixmap


def pin_pixmap(color: str, size: int = 16):
    """置顶图钉，和控制台 pin_icon 同一个素材。"""
    return svg_pixmap("pushpin", color, size)


def set_topmost(window, on: bool) -> None:
    """改 Z 序置顶/取消置顶，不重建窗口。和控制台 _toggle_pin 同一逻辑。"""
    import ctypes
    try:
        hwnd = int(window.winId())
    except Exception:
        return
    user32 = ctypes.windll.user32
    user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
    user32.SetWindowPos.restype = ctypes.c_int
    # -1 = HWND_TOPMOST, -2 = HWND_NOTOPMOST; 0x0002|0x0001 = SWP_NOMOVE|SWP_NOSIZE
    user32.SetWindowPos(ctypes.c_void_p(hwnd),
                        ctypes.c_void_p(-1 if on else -2),
                        0, 0, 0, 0, 0x0002 | 0x0001)
