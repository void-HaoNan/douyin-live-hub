"""从歌曲封面里取主色，再映射到主题色板里最接近的一档。

为什么是「映射到色板」而不是直接用封面的颜色：
- 主题只有一份强调色，全窗按钮/开关/歌词都跟着它；封面给一个任意色，
  对比度和观感会失控（深紫配深底就看不清了）。
- 色板是经过审美的 10 档，取最近的一档既跟着封面走，又不会翻车。

取色思路参考网易云那类「封面联动主题」的做法：缩到小图、按色相分桶、
按饱和度 × 明度加权投票，跳过接近白/黑/灰的像素（那些是背景和阴影）。
"""
from __future__ import annotations

import colorsys

#: 低于这个饱和度的像素算灰，参与投票会把配色拉脏
MIN_SATURATION = 0.18
#: 太暗/太亮的像素也跳过：黑边和白边在封面上很常见
MIN_VALUE = 0.18
MAX_VALUE = 0.97


def _hex_to_rgb(value: str) -> tuple[int, int, int]:
    text = str(value or "").strip().lstrip("#")
    if len(text) != 6:
        return (0, 0, 0)
    return (int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16))


def _rgb_to_hex(rgb: tuple[float, float, float]) -> str:
    red, green, blue = (max(0, min(255, round(channel))) for channel in rgb)
    return f"#{red:02x}{green:02x}{blue:02x}"


def dominant_hex(image) -> str:
    """QImage → 主色的 #rrggbb；取不到就返回空串。

    只做小图采样，几百次像素运算，界面线程里跑也不会卡。
    """
    if image is None or image.isNull():
        return ""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage

    small = image.scaled(48, 48, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
    small = small.convertToFormat(QImage.Format_RGB32)
    buckets: dict[int, list[float]] = {}
    for y in range(small.height()):
        for x in range(small.width()):
            color = small.pixelColor(x, y)
            hue, sat, val = colorsys.rgb_to_hsv(color.redF(), color.greenF(), color.blueF())
            if sat < MIN_SATURATION or val < MIN_VALUE or val > MAX_VALUE:
                continue
            key = int(hue * 12) % 12          # 12 个 30 度色相桶
            weight = sat * val
            item = buckets.setdefault(key, [0.0, 0.0, 0.0, 0.0])
            item[0] += color.redF() * weight
            item[1] += color.greenF() * weight
            item[2] += color.blueF() * weight
            item[3] += weight
    if not buckets:
        return ""
    best = max(buckets.values(), key=lambda item: item[3])
    if best[3] <= 0:
        return ""
    return _rgb_to_hex((best[0] / best[3] * 255, best[1] / best[3] * 255, best[2] / best[3] * 255))


def accent_for_image(image) -> str:
    """封面 → 直接可用的强调色（不走色板，任何颜色都行）。

    太亮/太暗的颜色当强调色会看不清字，这里把明度夹回可读区间，
    色相和饱和度保留，所以「封面的颜色」还在，只是更耐看。
    """
    import colorsys

    hex_color = dominant_hex(image)
    if not hex_color:
        return ""
    red, green, blue = _hex_to_rgb(hex_color)
    hue, sat, val = colorsys.rgb_to_hsv(red / 255.0, green / 255.0, blue / 255.0)
    val = min(max(val, 0.45), 0.88)
    sat = max(sat, 0.35)
    red, green, blue = colorsys.hsv_to_rgb(hue, sat, val)
    return _rgb_to_hex((red * 255, green * 255, blue * 255))
