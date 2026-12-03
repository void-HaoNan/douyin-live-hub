"""跑马灯绘制：超宽文本慢速左移并循环，短文本原地不动。

用法：
    state = MarqueeState()
    state.tick()                      # 每 40ms 调一次
    state.draw(painter, text, rect, lambda r, off: painter.drawText(r.translated(off, 0), ...))
"""
from __future__ import annotations

GAP = 80


class MarqueeState:
    def __init__(self, speed: float = 0.9):
        self.speed = float(speed)
        self.pos = 0.0

    def tick(self) -> None:
        self.pos += self.speed

    def reset(self) -> None:
        self.pos = 0.0

    def draw(self, painter, text: str, rect, paint) -> bool:
        """paint(rect, offset_x) 负责实际画字；返回是否在滚动。"""
        width = painter.fontMetrics().horizontalAdvance(text)
        if width <= rect.width():
            paint(rect, 0)
            return False
        # 以中心为起点：首帧文字居中，再慢慢向左滚，滚完回到中间
        span = width - rect.width() + GAP
        offset = (rect.width() - width) // 2 - int(self.pos % span)
        painter.save()
        painter.setClipRect(rect)
        paint(rect, offset)
        paint(rect, offset + width + GAP)
        painter.restore()
        return True
