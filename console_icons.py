"""控制台图标：统一从 assets/icons 取 SVG，渲染时染色。

P7 拆分产物：原来在 控制台.py 里，搬出来单独一个文件，控制台仍然从这里 import，
旧代码一行不用改。依赖只有标准库和 PySide6，不碰主题、不碰界面状态。

2026-11-17（M7）：补上自绘关闭叉 `close_pixmap`，二级窗口标题栏和悬浮窗共用。
图标一律用 QPainter 画，不用字体字形（审美规范 H12）。
"""
from __future__ import annotations

import os
import re

from lib import apppaths

ICON_DIR = os.path.join(apppaths.res_dir(), "assets", "icons")


def close_pixmap(color: str = "#6e6e73", size: int = 26, pen_width: float = 1.6):
    """二级窗口右上角的关闭叉：矢量绘制，传入什么颜色就重染成什么颜色。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPen, QPixmap

    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setPen(QPen(QColor(color), pen_width))
    inset = max(6.0, size * 0.35)
    far = size - inset
    painter.drawLine(int(inset), int(inset), int(far), int(far))
    painter.drawLine(int(far), int(inset), int(inset), int(far))
    painter.end()
    return pixmap



def svg_icon(name: str, color: str = "#1d1d1f", size: int = 16):
    """统一图标：assets/icons 下那套 SVG（阿里 Ant Design 图标，MIT），渲染时染色。

    全控制台只用这一套，粗细和留白一致；换颜色改 fill 就行，不依赖字体。
    """
    from PySide6.QtCore import QByteArray, Qt
    from PySide6.QtGui import QIcon, QPainter, QPixmap
    from PySide6.QtSvg import QSvgRenderer

    path = os.path.join(ICON_DIR, name + ".svg")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            markup = handle.read()
    except Exception:  # noqa: BLE001 - 图标缺失就返回空图标，不能拖崩界面
        return QIcon()
    markup = re.sub(r'fill="(?!none)[^"]*"', f'fill="{color}"', markup)
    markup = re.sub(r'stroke="(?!none)[^"]*"', f'stroke="{color}"', markup)
    if "fill=" not in markup.split("<path")[0]:
        markup = markup.replace("<svg ", f'<svg fill="{color}" ', 1)
    renderer = QSvgRenderer(QByteArray(markup.encode("utf-8")))
    scale = 2
    pixmap = QPixmap(size * scale, size * scale)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    pixmap.setDevicePixelRatio(scale)
    return QIcon(pixmap)


def clothes_icon(color: str = "#6e6e73", size: int = 16):
    """主题入口：用统一图标集里的衣服图标。"""
    return svg_icon("skin", color, size)


def pin_icon(color: str = "#6e6e73", size: int = 16):
    """窗口置顶：统一图标集里的图钉。"""
    return svg_icon("pushpin", color, size)


def douyin_icon(color: str = "#1d1d1f", size: int = 16):
    """抖音：品牌图形（Simple Icons，CC0），渲染时染色。"""
    return svg_icon("douyin", color, size)


def bilibili_icon(color: str = "#1d1d1f", size: int = 16):
    """B站：品牌小电视（Simple Icons，CC0）。"""
    return svg_icon("bilibili", color, size)


def settings_icon(color: str = "#6e6e73", size: int = 16):
    """设置入口：统一图标集里的齿轮。"""
    return svg_icon("setting", color, size)


def eye_icon(color: str = "#86868b", size: int = 16, open_eye: bool = True):
    """密钥框右边的小眼睛：睁眼=现在是明文，闭眼=现在是打码。"""
    return svg_icon("eye" if open_eye else "eye-off", color, size)


