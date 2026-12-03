"""界面字体：阿里巴巴普惠体（免费商用），随项目放在 assets/fonts。

首次调用时注册到 Qt，返回可用字体族名；文件缺失时回退到系统字体。
"""

from __future__ import annotations

import os

from PySide6.QtGui import QFont, QFontDatabase

from lib import apppaths

FONT_DIR = os.path.join(apppaths.res_dir(), "assets", "fonts")
FILES = ("AlibabaPuHuiTi-Regular.ttf", "AlibabaPuHuiTi-Medium.ttf", "AlibabaPuHuiTi-Bold.ttf")
FAMILY = "Alibaba PuHuiTi"
FALLBACK = "HarmonyOS Sans SC"

_loaded = False


def install() -> str:
    """把字体文件注册给 Qt，返回可用的族名。只做一次。"""
    global _loaded
    if _loaded:
        return FAMILY
    _loaded = True
    # 不再先调 QFontDatabase.families()：那一次全量枚举会让 DirectWrite 探测
    # Fixedsys/Modern/Roman/Script/MS Serif 这些老式位图字体，每次启动刷 6 条告警
    # （2026-11-12 实测 runtime.log 里 1358 条 CreateFontFaceFromHDC）。
    for name in FILES:
        path = os.path.join(FONT_DIR, name)
        if not os.path.isfile(path):
            continue
        font_id = QFontDatabase.addApplicationFont(path)
        if font_id >= 0:
            families = QFontDatabase.applicationFontFamilies(font_id)
            if families:
                return families[0]
    return FALLBACK


def base_font(size: float = 10.5) -> QFont:
    font = QFont(install(), size)
    font.setStyleStrategy(QFont.PreferAntialias)
    font.setHintingPreference(QFont.PreferNoHinting)
    return font


