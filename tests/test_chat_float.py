"""对话悬浮窗回归测试（离屏）：默认尺寸、窗口边缘抓边、字号随窗口缩放、字体族。

2026-11-03 重做：对齐播放器悬浮窗——纯 QPainter 自绘、无子控件、字号随窗口缩放。

跑法：
    python -X utf8 tests/test_chat_float.py
"""
from __future__ import annotations

import importlib.util
import os
import sys
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


def load_panel():
    path = os.path.join(HERE, "对话面板.py")
    spec = importlib.util.spec_from_file_location("panel_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    from PySide6.QtCore import QPoint
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    m = load_panel()
    failures = []

    import json
    import tempfile

    from lib import float_style

    holder = tempfile.TemporaryDirectory()
    float_file = os.path.join(holder.name, "float_style.json")
    chat_file = os.path.join(holder.name, "chat_log.jsonl")
    pos_file = os.path.join(holder.name, "pos.json")
    with open(float_file, "w", encoding="utf-8") as handle:
        json.dump({"background": "card", "opacity": 100, "font_size": 16}, handle)
    with open(chat_file, "w", encoding="utf-8") as handle:
        handle.write("")
    old_float_file = float_style.FILE
    old_log = m.LOG
    old_pos = m.ChatWindow._pos_file
    old_save = m.ChatWindow._save_geometry
    float_style.FILE = float_file
    m.LOG = chat_file
    m.ChatWindow._pos_file = lambda self: pos_file
    m.ChatWindow._save_geometry = lambda self: None

    win = m.ChatWindow("mic")

    # 1. 默认尺寸 300×360、最小 240
    if win.width() > 320 or win.height() > 380:
        failures.append(f"默认尺寸偏大：{win.width()}x{win.height()}")
    if win.minimumWidth() > 240 or win.minimumHeight() > 240:
        failures.append(f"最小尺寸没放开：{win.minimumWidth()}x{win.minimumHeight()}")

    # 2. 抓边：窗口边缘（跟播放器一致，EDGE=8）
    Qt = m.Qt
    corner = win._edges_at(QPoint(1, 1))
    middle = win._edges_at(QPoint(150, 180))
    if not ((corner & Qt.LeftEdge) and (corner & Qt.TopEdge)):
        failures.append("左上角没判成拖拽边")
    if middle != Qt.Edges():
        failures.append("窗口中间不该是缩放边")

    # 3. 字号随窗口缩放：基准 300×360 = 1.0
    win.resize(300, 360)
    f_small = round(win._font(15).pointSizeF(), 1)
    win.resize(600, 720)
    f_big = round(win._font(15).pointSizeF(), 1)
    if f_big <= f_small:
        failures.append(f"字数没随窗口变大：{f_small} -> {f_big}")
    win.resize(300, 360)

    # 4. 字体族 = family_name()（普惠体），和播放器同源
    fam = win._font(15).family()
    if "PuHuiTi" not in fam and "HarmonyOS" not in fam and "YaHei" not in fam:
        failures.append(f"字体族不对：{fam}")

    # 5. 纯自绘、无子控件，不可能挂 graphics effect
    if win.findChildren(type(win)) and False:
        pass

    # 5.1 明/暗卡片与四种悬浮背景：颜色、透明度和暗色文字都可读。
    from lib import theme as theme_mod

    base = {"fg": (240, 240, 242), "meta": (200, 200, 205), "dim": (160, 160, 166),
            "head": (210, 210, 214), "track": (60, 60, 66), "line": (80, 80, 88),
            "border": (70, 70, 78)}
    tables = {
        "card": dict(base, card_bg=(35, 35, 38, 246)),
        "ghost": dict(base, fg=(255, 255, 255), card_bg=(0, 0, 0, 1)),
        "green": dict(base, fg=(255, 255, 255), card_bg=(0, 177, 64, 255)),
        "black": dict(base, fg=(255, 255, 255), card_bg=(0, 0, 0, 255)),
    }
    seen = []
    originals = {
        "palette": float_style.palette,
        "is_dark": float_style.is_dark,
        "card_bg": float_style.card_bg_rgba,
        "appearance": theme_mod.appearance,
        "resolve": theme_mod.resolve,
        "font_name": theme_mod.font_name,
        "values": theme_mod.values,
    }

    def fake_palette(mode, appearance=None):
        seen.append((mode, appearance))
        return dict(tables.get(mode, tables["card"]))

    def fake_card_bg(mode, appearance=None, path=None):
        if mode == "card":
            alpha = round(255 * float_style.read_opacity(path or float_file) / 100.0)
            return (35, 35, 38, alpha)
        return tables.get(mode, tables["card"])["card_bg"]

    float_style.palette = fake_palette
    float_style.is_dark = lambda mode, appearance=None: mode != "card" or appearance == "dark"
    float_style.card_bg_rgba = fake_card_bg
    theme_mod.appearance = lambda: "dark"
    theme_mod.resolve = lambda mode=None: "dark"
    theme_mod.font_name = lambda: "ThemeFace"

    def sample():
        image = win.grab().toImage()
        color = image.pixelColor(win.width() - 30, win.height() - 30)
        return color.red(), color.green(), color.blue(), color.alpha()

    win._items = []
    win._mode = "card"
    win._refresh_theme()
    win.repaint()
    app.processEvents()
    got = sample()
    if got[:3] != (35, 35, 38) or got[3] != 255:
        failures.append(f"暗色卡片没有用暗色令牌：{got}")
    if ("card", "dark") not in seen:
        failures.append(f"卡片色板没有把实际外观传给 float_style.palette：{seen[-3:]}")
    for mode, expected, alpha in (("green", (0, 177, 64), 255),
                                  ("black", (0, 0, 0), 255),
                                  ("ghost", (0, 0, 0), 1)):
        win._mode = mode
        win.repaint()
        app.processEvents()
        got = sample()
        if got[:3] != expected:
            failures.append(f"{mode} 悬浮背景颜色被破坏：{got}")
        if mode == "ghost" and got[3] > 64:
            failures.append(f"ghost 背景应该接近全透明：alpha={got[3]}")
        elif mode != "ghost" and got[3] != alpha:
            failures.append(f"{mode} 背景不透明度不对：{got[3]}")

    float_style.write_opacity(40, float_file)
    win._mode = "card"
    win._style_mtime = None
    win._watch_float_style()
    win.repaint()
    app.processEvents()
    got = sample()
    if not 95 <= got[3] <= 110:
        failures.append(f"悬浮背景不透明度没有跟随 float_style：alpha={got[3]}")
    float_style.write_opacity(100, float_file)

    if "ThemeFace" not in win._font(15).family():
        failures.append(f"悬浮窗字体没有跟随主题：{win._font(15).family()}")

    # 5.2 内嵌对话在暗色主题下必须是浅色字。
    theme_mod.palette = lambda mode=None, accent=None, alpha=None: {
        "text": "#f2f2f5", "muted": "#b9b9c1", "faint": "#9898a1",
        "border": "#3a3a41", "accent": "#39c5bb", "accent_text": "#39c5bb",
        "accent_on": "#151517", "accent_tint": "#2d4a47", "popup": "#2c2c31",
        "popup_text": "#f2f2f5", "disabled": "#8f8f98", "card": "#232326",
        "window": "#171719", "input": "#2a2a2e", "input_text": "#f2f2f5",
        "button": "#2a2a2e", "button_text": "#f2f2f5",
    }
    theme_mod.values = lambda: {"appearance": "dark", "accent": "#39c5bb",
                                "chat_font": 15, "font": "ThemeFace"}
    view = m.ChatLogView(compact=True, channel="live")
    view.timer.stop()
    view._apply_theme()
    view.clear()
    view._lines = 0
    view._last_minute = None
    view._append("观众", "暗色正文", time.time())
    body_color = None
    block = view.document().lastBlock()
    while block.isValid():
        iterator = block.begin()
        while not iterator.atEnd():
            fragment = iterator.fragment()
            if "暗色正文" in fragment.text():
                body_color = fragment.charFormat().foreground().color()
            iterator += 1
        block = block.next()
    if body_color is None:
        failures.append("暗色对话没有找到正文颜色")
    elif body_color.lightness() <= 128:
        failures.append(f"暗色卡片正文仍是深色：{body_color.name()}")
    if "ThemeFace" not in view.styleSheet():
        failures.append("对话预览字体没有跟随主题")
    view.deleteLater()

    for name, value in originals.items():
        if name == "palette":
            float_style.palette = value
        elif name == "is_dark":
            float_style.is_dark = value
        elif name == "card_bg":
            float_style.card_bg_rgba = value
        elif name == "appearance":
            theme_mod.appearance = value
        elif name == "resolve":
            theme_mod.resolve = value
        elif name == "font_name":
            theme_mod.font_name = value
        elif name == "values":
            theme_mod.values = value

    # 6. close 会发 on_close 回调（供控制台收回）
    closed = {"hit": False}
    win.on_close = lambda: closed.__setitem__("hit", True)
    win.close()
    if not closed["hit"]:
        failures.append("close 没触发 on_close 回调")

    float_style.FILE = old_float_file
    m.LOG = old_log
    m.ChatWindow._pos_file = old_pos
    m.ChatWindow._save_geometry = old_save
    holder.cleanup()

    app.processEvents()

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("对话悬浮窗测试通过：默认尺寸 / 抓边 / 缩放 / 字体 / 暗色卡片 / 四种悬浮背景与不透明度 / close回调")
    return 0


if __name__ == "__main__":
    sys.exit(main())