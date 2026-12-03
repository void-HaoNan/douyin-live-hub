"""封面绘制的唯一实现：控制台和悬浮窗都调这里，别再各画一遍。

以前的毛病：控制台用两倍分辨率绘制再缩小，旋转边缘干净；悬浮窗直接缩放原图，
一转就发糊、边缘起锯齿，两种封面样式也没跟着主题走。现在统一走 render_cover()：

- 方形 = 圆角方图，唱片 = 圆形 + 旋转（外加两圈浅色纹路和中心孔）；
- 先在 2 倍分辨率下裁切，再缩回目标尺寸，旋转不发糊；
- 放大后的底图按 (源图, 尺寸, 样式) 缓存，转角度只重画一次叠加，不再每帧重采样。
"""
from __future__ import annotations

_cache: dict[tuple, object] = {}


def render_cover(pix, side: int, mode: str = "square", angle: float = 0.0):
    """把封面画成指定样式的方图/唱片。``pix`` 为空或尺寸非法时原样返回。"""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPixmap

    try:
        if pix is None or pix.isNull() or int(side) <= 0:
            return pix
    except Exception:
        return pix

    side = int(side)
    big = side * 2
    key = (pix.cacheKey(), big, mode)
    base = _cache.get(key)
    if base is None:
        scaled = pix.scaled(big, big, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        x = max(0, (scaled.width() - big) // 2)
        y = max(0, (scaled.height() - big) // 2)
        cropped = scaled.copy(x, y, big, big)
        base = QPixmap(big, big)
        base.fill(Qt.transparent)
        painter = QPainter(base)
        painter.setRenderHint(QPainter.Antialiasing)
        path = QPainterPath()
        if mode == "vinyl":
            path.addEllipse(0, 0, big, big)
        else:
            path.addRoundedRect(0, 0, big, big, 20, 20)
        painter.setClipPath(path)
        painter.drawPixmap(0, 0, cropped)
        painter.end()
        _cache[key] = base
        if len(_cache) > 6:
            _cache.pop(next(iter(_cache)))

    out = QPixmap(side, side)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
    clip = QPainterPath()
    if mode == "vinyl":
        clip.addEllipse(0, 0, side, side)
    else:
        clip.addRoundedRect(0, 0, side, side, 10, 10)
    painter.setClipPath(clip)
    if mode == "vinyl" and angle:
        painter.translate(side / 2, side / 2)
        painter.rotate(angle)
        painter.translate(-side / 2, -side / 2)
    painter.drawPixmap(0, 0, side, side, base)

    if mode == "vinyl":
        painter.setClipping(False)
        painter.setBrush(Qt.NoBrush)
        ring = QPen(QColor(255, 255, 255, 26))
        ring.setWidth(1)
        painter.setPen(ring)
        for ratio in (0.34, 0.46, 0.58):
            inset = int(side * (1 - ratio) / 2)
            painter.drawEllipse(inset, inset, side - inset * 2, side - inset * 2)
        painter.setPen(Qt.NoPen)
        # 中心孔：挖成**透明**，让底下背景透出来——控制台是白卡片就显白，
        # 悬浮窗放在黑背景上就显黑，不会再出现一个突兀的白点（2026-11-10 用户反馈）。
        # 再补一圈很淡的深/浅细边，任何底色下都看得出这是唱片孔。
        hole = 22
        cx = side // 2
        painter.setCompositionMode(QPainter.CompositionMode_Clear)
        painter.setBrush(Qt.black)
        painter.drawEllipse(cx - hole // 2, cx - hole // 2, hole, hole)
        painter.setCompositionMode(QPainter.CompositionMode_SourceOver)
        painter.setBrush(Qt.NoBrush)
        painter.setPen(QPen(QColor(0, 0, 0, 45), 1))
        painter.drawEllipse(cx - hole // 2, cx - hole // 2, hole, hole)
        painter.setPen(QPen(QColor(255, 255, 255, 40), 1))
        painter.drawEllipse(cx - hole // 2 + 1, cx - hole // 2 + 1, hole - 2, hole - 2)
        # 唱片外沿：一圈细深边，浅色底上也像一张唱片
        painter.setPen(QPen(QColor(0, 0, 0, 45), 2))
        painter.setBrush(Qt.NoBrush)
        painter.drawEllipse(1, 1, side - 2, side - 2)

    painter.setClipping(False)
    pen = QPen(QColor(0, 0, 0, 30))
    pen.setWidth(1)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    if mode == "vinyl":
        painter.drawEllipse(0, 0, side, side)
    else:
        painter.drawRoundedRect(0, 0, side, side, 10, 10)
    painter.end()
    return out


def thumb_pixmap(source, side: int = 40, radius: int = 8):
    """圆角缩略图：歌单列表和歌单弹窗共用这一份，别再各画一遍。

    source 可以是 QPixmap，也可以是图片字节；解析失败返回 None。
    """
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPainter, QPainterPath, QPixmap

    side = int(side)
    if side <= 0:
        return None
    if isinstance(source, (bytes, bytearray)):
        pix = QPixmap()
        if not pix.loadFromData(bytes(source)):
            return None
    else:
        pix = source
    if pix is None or pix.isNull():
        return None
    scaled = pix.scaled(side, side, Qt.KeepAspectRatioByExpanding,
                        Qt.SmoothTransformation)
    out = QPixmap(side, side)
    out.fill(Qt.transparent)
    painter = QPainter(out)
    painter.setRenderHint(QPainter.Antialiasing, True)
    path = QPainterPath()
    path.addRoundedRect(0, 0, side, side, int(radius), int(radius))
    painter.setClipPath(path)
    painter.drawPixmap(0, 0, scaled)
    painter.end()
    return out


def is_flat_image(data) -> bool:
    """是不是纯色占位图：网易云缺封面时会返回一整块纯色（常见是洋红），
    这种别贴上去，保留列表里的 ♪ 占位更干净。"""
    from PySide6.QtGui import QImage

    try:
        image = QImage.fromData(bytes(data))
    except Exception:
        return False
    if image.isNull():
        return True
    width, height = image.width(), image.height()
    if width < 2 or height < 2:
        return True
    points = ((0, 0), (width - 1, 0), (0, height - 1),
              (width - 1, height - 1), (width // 2, height // 2), (width // 4, height // 2))
    first = image.pixel(*points[0])
    r0 = (first >> 16) & 0xFF
    g0 = (first >> 8) & 0xFF
    b0 = first & 0xFF
    for x, y in points[1:]:
        value = image.pixel(x, y)
        if (abs(((value >> 16) & 0xFF) - r0) > 12 or abs(((value >> 8) & 0xFF) - g0) > 12
                or abs((value & 0xFF) - b0) > 12):
            return False   # 有颜色差异就是真封面，JPEG 噪点允许 ±12


# 旋转速度只在这里定义：控制台和悬浮窗都用它，别再各自 +0.25 / +1.2
ROTATE_DEG_PER_SEC = 7.5


class CoverSpinner:
    """唱片封面旋转：按真实时间推进，和刷新频率无关。

    控制台 33 毫秒一跳、悬浮窗 40 毫秒一跳，以前各自加固定角度，
    所以两边转速差好几倍。现在都按「秒」算角度，两边自然一样快。
    """

    def __init__(self, speed: float = ROTATE_DEG_PER_SEC):
        self.speed = float(speed)
        self.angle = 0.0
        self._last: float | None = None

    def tick(self, playing: bool = True, now: float | None = None) -> float:
        import time

        current = time.monotonic() if now is None else float(now)
        if self._last is None:
            self._last = current
        step = max(0.0, min(0.5, current - self._last))  # 卡一下也不跳格
        self._last = current
        if playing:
            self.angle = (self.angle + step * self.speed) % 360
        return self.angle
