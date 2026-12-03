"""按钮/输入框/色点的尺寸、对齐与遮挡检查。"""
from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)
from test_settings_dialog import Host, fake_get

import console_settings
import console_shell
from console_dialogs import ThemeDialog
from console_settings import SettingsDialog, Stepper
from console_shell import dialog_qss, standard_button
from lib import asr_matrix, settings, settings_catalog, theme

SENTINEL = {
    "window": "#101112", "card": "#202122", "text": "#f0f1f2",
    "muted": "#c0c1c2", "faint": "#a0a1a2", "border": "#303132",
    "hairline": "rgba(255,255,255,24)", "button": "#404142",
    "button_text": "#f1f2f3", "button_hover": "#505152",
    "button_pressed": "#606162", "button_border": "#707172",
    "input": "#808182", "input_text": "#f2f3f4",
    "input_border": "#909192", "placeholder": "#b0b1b2",
    "popup": "#a0a1a3", "popup_text": "#f3f4f5",
    "popup_border": "#b0b1b3", "popup_hover": "#c0c1c3",
    "disabled": "#d0d1d2", "disabled_bg": "#e0e1e2",
    "list_bg": "#808183", "list_hover": "#909193",
    "shadow": "rgba(0,0,0,120)", "danger": "#ff0102",
    "warning": "#ffaa01", "success": "#01ff02",
    "accent": "#123456", "accent_on": "#ffffff", "accent_text": "#654321",
    "accent_soft": "#223344", "accent_tint": "#334455",
    "accent_hover": "#445566", "list_selected": "#556677",
    "list_selected_text": "#f4f5f6", "nav_text": "#778899",
    "nav_selected_text": "#ffffff", "scroll": "#8899aa",
    "scroll_hover": "#99aabb", "primary_text": "#ffffff",
    "menu": "#111213", "menu_text": "#f5f6f7", "menu_border": "#212223",
    "menu_hover": "#313233", "menu_hover_text": "#f6f7f8",
    "tooltip": "#414243", "tooltip_text": "#f7f8f9",
    "tooltip_border": "#515253", "mode": "dark",
}


def _rgb(value) -> tuple:
    if isinstance(value, tuple):
        return tuple(value[:3])
    text = str(value).strip().lstrip("#")
    if len(text) == 3:
        text = "".join(char * 2 for char in text)
    return tuple(int(text[index:index + 2], 16) for index in (0, 2, 4))


def _stub_palette(tokens: dict, seen: list | None = None):
    def fake(mode=None, accent=None, card_alpha=None):
        if seen is not None:
            seen.append(mode)
        return dict(tokens)
    return fake


def check_theme_shell(app, failures: list) -> None:
    """共享外壳：三模式、语义 QSS、自绘图标、弹层与暗色/字体热更新。"""
    original_palette = theme.palette
    original_font = getattr(theme, "font_name", None)
    original_appearance = getattr(theme, "appearance", None)
    original_resolve = getattr(theme, "resolve", None)
    try:
        theme.palette = _stub_palette(SENTINEL)
        theme.font_name = lambda: "ThemeTestFace"
        qss = dialog_qss("dark")
        required_selectors = [
            "QFrame#card", "QLineEdit:disabled", "QComboBox:disabled",
            "QComboBox::drop-down", "QComboBox::down-arrow",
            "QComboBox QAbstractItemView", "QComboBox QAbstractItemView::item:hover",
            "QComboBox QAbstractItemView::item:selected",
            "QComboBox QAbstractItemView::item:disabled",
            "QPushButton:disabled", "QPushButton#primary",
            "QPushButton#stepperButton", "QListWidget#nav::item:selected",
            "QListWidget::item:disabled", "QScrollBar::handle:vertical",
            "QMenu::item:selected", "QMenu::item:disabled", "QToolTip",
        ]
        for selector in required_selectors:
            if selector not in qss:
                failures.append(f"共享 QSS 缺少选择器：{selector}")
        lowered = qss.lower()
        for key in ("popup", "popup_text", "accent_tint", "disabled", "input",
                    "button", "card", "text", "muted", "danger"):
            if SENTINEL[key].lower() not in lowered:
                failures.append(f"共享 QSS 没有消费语义令牌 {key}={SENTINEL[key]}")
        if 'font-family:"ThemeTestFace"' not in qss:
            failures.append("共享 QSS 没有使用主题字体")
        for legacy in ("#dedee5", "#f7f7fa", "#f2f2f7", "#86868b", "#e5e5ea"):
            if legacy in lowered:
                failures.append(f"共享 QSS 仍写死旧颜色 {legacy}")

        seen = []
        dark_tokens = dict(SENTINEL)
        light_tokens = dict(SENTINEL, card="#fafafa", text="#111111",
                            popup="#fbfbfc", disabled="#777777")
        def by_mode(mode=None, accent=None, card_alpha=None):
            seen.append(mode)
            return dict(dark_tokens if mode == "dark" else light_tokens)
        theme.palette = by_mode
        light_qss, dark_qss = dialog_qss("light"), dialog_qss("dark")
        if light_qss == dark_qss or seen[-1] != "dark":
            failures.append("共享 QSS 没有按 light/dark 取不同令牌")
        if "#fafafa" not in light_qss or "#202122" not in dark_qss:
            failures.append("共享 QSS 的卡片底色没有跟随外观模式")
        theme.appearance = lambda: "system"
        theme.resolve = lambda mode=None: "dark"
        if console_shell.tokens().get("card") != "#202122":
            failures.append("system 外观没有解析成实际深浅色后再取令牌")

        # 外壳绘制必须每次读令牌，不能在构造时把白卡写死。
        theme.palette = _stub_palette(SENTINEL)
        dialog = QDialog()
        console_shell.attach_card_shell(dialog)
        dialog.resize(120, 80)
        dialog.show()
        app.processEvents()

        def center_rgb() -> tuple:
            image = dialog.grab().toImage()
            color = image.pixelColor(60, 40)
            return (color.red(), color.green(), color.blue())

        if center_rgb() != _rgb(SENTINEL["card"]):
            failures.append(f"外壳底色没有从令牌取：{center_rgb()}")
        theme.palette = _stub_palette(dict(SENTINEL, card="#0a0b0c"))
        dialog.repaint()
        app.processEvents()
        if center_rgb() != (10, 11, 12):
            failures.append("主题变化后外壳仍停在旧底色（构造时固定）")
        dialog.close()
        dialog.deleteLater()

        # ThemeAwareDialog：原地重刷 QSS、保留子类追加样式、重染自绘关闭图标。
        theme.palette = _stub_palette(SENTINEL)
        aware = console_shell.ThemeAwareDialog(None, title="测试")
        aware.show()
        app.processEvents()
        box = QVBoxLayout(aware)
        box.addLayout(console_shell.dialog_header(aware, "测试"))
        aware.setStyleSheet(dialog_qss() + "QSlider{min-height:22px;}")
        close = next((button for button in aware.findChildren(QPushButton)
                      if button.property("themeIconKind") == "dialogClose"), None)
        if close is None:
            failures.append("对话框标题栏没有可重染的关闭按钮")
        elif close.text():
            failures.append("关闭按钮用字形凑图标")
        theme.palette = _stub_palette(dict(SENTINEL, card="#232326",
                                           muted="#dddddd", popup="#26262a"))
        aware.restyle()
        sheet = aware.styleSheet()
        if "#232326" not in sheet:
            failures.append("ThemeAwareDialog 没有在暗色下重刷卡片令牌")
        if "QSlider{min-height:22px;}" not in sheet:
            failures.append("ThemeAwareDialog 重刷样式时丢掉了子类追加的 QSS")
        if close is not None and str(getattr(close, "_theme_icon_color", "")).lower() != "#dddddd":
            failures.append("主题变化后关闭按钮图标没有重染")
        theme.font_name = lambda: "SecondFace"
        aware.restyle()
        if 'font-family:"SecondFace"' not in aware.styleSheet():
            failures.append("主题字体变化没有在原地生效")
        if not aware.isVisible() or aware.result() != 0:
            failures.append("主题热更新把二级窗口关掉了")
        aware.close()
        aware.deleteLater()

        # 自绘图标本身可重染，且不是字形。
        from console_icons import close_pixmap
        pix = close_pixmap("#123456", 26)
        image = pix.toImage()
        hit = any(image.pixelColor(x, y).name().lower() == "#123456"
                  and image.pixelColor(x, y).alpha() > 0
                  for x in range(image.width()) for y in range(image.height()))
        if not hit:
            failures.append("关闭图标没有按传入颜色重染")

        # 下拉弹层：圆角矢量底 + 令牌配色。
        from console_widgets import NoWheelCombo, _RoundedPopupBG, popup_qss
        theme.palette = _stub_palette(SENTINEL)
        popup_sheet = popup_qss()
        if "QListView::item:disabled" not in popup_sheet:
            failures.append("下拉弹层缺少禁用项样式")
        for key in ("popup_text", "disabled"):
            if SENTINEL[key].lower() not in popup_sheet.lower():
                failures.append(f"下拉弹层没有消费令牌 {key}")
        surface = QWidget()
        surface.setAttribute(Qt.WA_TranslucentBackground, True)
        surface.resize(70, 44)
        surface.installEventFilter(_RoundedPopupBG(surface))
        surface.show()
        app.processEvents()
        image = surface.grab().toImage()
        pixel = image.pixelColor(35, 22)
        if (pixel.red(), pixel.green(), pixel.blue()) != _rgb(SENTINEL["popup"]):
            failures.append("下拉弹层圆角底没有用 popup 令牌上色")
        surface.close()
        surface.deleteLater()

        combo = NoWheelCombo()
        combo.addItems(["第一项", "第二项"])
        combo.resize(140, 32)
        combo.show()
        app.processEvents()
        image = combo.grab().toImage()
        arrow_pixels = 0
        for x in range(max(0, combo.width() - 30), combo.width()):
            for y in range(combo.height()):
                color = image.pixelColor(x, y)
                if color.alpha() > 200 and (color.red(), color.green(),
                                            color.blue()) == _rgb(SENTINEL["muted"]):
                    arrow_pixels += 1
        if arrow_pixels < 2:
            failures.append("下拉箭头不是可重染的矢量绘制")
        combo.close()
        combo.deleteLater()

        # 直播采集界面：卡片/文字/边框同样走语义令牌，不再写死白卡。
        try:
            import live_overlay
            overlay_sheet = live_overlay.overlay_qss(SENTINEL)
        except AttributeError:
            failures.append("直播采集界面没有统一的 overlay_qss 入口")
        else:
            overlay_lower = overlay_sheet.lower()
            for key in ("card", "text", "border"):
                if SENTINEL[key].lower() not in overlay_lower:
                    failures.append(f"直播采集界面没有消费令牌 {key}")
            menu_sheet = live_overlay.menu_qss(SENTINEL).lower()
            if SENTINEL["popup"].lower() not in menu_sheet:
                failures.append("直播采集界面的菜单没有消费弹层令牌")
    finally:
        theme.palette = original_palette
        if original_font is not None:
            theme.font_name = original_font
        if original_appearance is not None:
            theme.appearance = original_appearance
        if original_resolve is not None:
            theme.resolve = original_resolve


def _popup_partial_pixels(image, box) -> int:
    x0, y0, x1, y1 = box
    return sum(
        1
        for y in range(max(0, y0), min(image.height(), y1))
        for x in range(max(0, x0), min(image.width(), x1))
        if 0 < image.pixelColor(x, y).alpha() < 255
    )


def _popup_token_hits(image, rect, rgb) -> int:
    hits = 0
    for y in range(max(0, rect.top()), min(image.height(), rect.bottom() + 1)):
        for x in range(max(0, rect.left()), min(image.width(), rect.right() + 1)):
            color = image.pixelColor(x, y)
            if color.alpha() > 200 and (color.red(), color.green(), color.blue()) == rgb:
                hits += 1
    return hits


def check_popup_rounding(app, failures: list) -> None:
    """真实弹层截图：圆角必须是抗锯齿 alpha，列表/容器透明，普通项不铺方底。"""
    original_palette = theme.palette
    theme.palette = _stub_palette(SENTINEL)
    combo = None
    try:
        from console_widgets import NoWheelCombo

        combo = NoWheelCombo()
        combo.addItems(["普通一", "当前项", "普通二", "禁用项"])
        combo.model().item(3).setEnabled(False)
        combo.setCurrentIndex(1)
        combo.resize(200, 32)
        combo.show()
        app.processEvents()
        combo.showPopup()
        app.processEvents()
        view = combo.view()
        pop = view.window()
        if not pop.isVisible() or pop.width() < 60 or pop.height() < 60:
            failures.append("下拉弹层没有真实展开，无法检查圆角")
            return

        image = pop.grab().toImage()
        width, height = image.width(), image.height()
        if not pop.mask().isEmpty():
            failures.append("下拉弹层仍在使用 1-bit 窗口遮罩，圆角会锯齿")

        for label, x, y in (("左上", 0, 0), ("右上", width - 1, 0),
                            ("左下", 0, height - 1), ("右下", width - 1, height - 1)):
            alpha = image.pixelColor(x, y).alpha()
            if alpha > 8:
                failures.append(f"下拉弹层{label}角没有透明：alpha={alpha}")

        for label, box in (("左上", (0, 0, 16, 16)),
                           ("右上", (width - 16, 0, width, 16)),
                           ("左下", (0, height - 16, 16, height)),
                           ("右下", (width - 16, height - 16, width, height))):
            partial = _popup_partial_pixels(image, box)
            if partial < 6:
                failures.append(f"下拉弹层{label}圆角没有抗锯齿：部分透明像素={partial}")

        for label, x, y in (("上边", width // 2, 0), ("下边", width // 2, height - 1),
                            ("左边", 0, height // 2), ("右边", width - 1, height // 2)):
            if image.pixelColor(x, y).alpha() < 250:
                failures.append(f"下拉弹层{label}的圆角底没有铺满")
        border = image.pixelColor(width // 2, 0)
        if (border.red(), border.green(), border.blue()) != _rgb(SENTINEL["popup_border"]):
            failures.append("下拉弹层边框没有使用 popup_border 令牌")

        if view.grab().toImage().pixelColor(1, 1).alpha() != 0:
            failures.append("下拉列表没有透明，普通选项会露出方底")

        popup_rgb = _rgb(SENTINEL["popup"])
        accent_rgb = _rgb(SENTINEL["accent_tint"])
        disabled_rgb = _rgb(SENTINEL["disabled"])
        text_rgb = _rgb(SENTINEL["popup_text"])

        def row_rect(row: int):
            return view.visualRect(combo.model().index(row, 0))

        def row_point(row: int, x: int, y: int):
            return view.mapTo(pop, QPoint(x, y))

        ordinary = row_rect(2)
        for x, y in ((ordinary.left() + 4, ordinary.center().y()),
                     (ordinary.right() - 4, ordinary.center().y())):
            color = image.pixelColor(row_point(2, x, y))
            if (color.red(), color.green(), color.blue()) != popup_rgb or color.alpha() < 250:
                failures.append("普通选项铺了不透明方底")
                break
        ordinary_image = ordinary.translated(view.pos())
        if _popup_token_hits(image, ordinary_image, text_rgb) < 5:
            failures.append("普通选项的文字没有使用弹层正文令牌")

        selected = row_rect(1)
        selected_center = image.pixelColor(row_point(
            1, selected.center().x(), selected.center().y()))
        if (selected_center.red(), selected_center.green(),
                selected_center.blue()) != accent_rgb:
            failures.append("当前选项没有用 accent_tint 画选中底")
        selected_corner = image.pixelColor(row_point(
            1, selected.left() + 1, selected.top() + 1))
        if (selected_corner.red(), selected_corner.green(),
                selected_corner.blue()) != popup_rgb:
            failures.append("当前选项的选中底仍是方角（角部被底色覆盖）")

        disabled_image = row_rect(3).translated(view.pos())
        if _popup_token_hits(image, disabled_image, disabled_rgb) < 5:
            failures.append("禁用选项的文字没有使用 disabled 令牌")

        combo.hidePopup()
        app.processEvents()
        combo.addItems([f"长列表 {index}" for index in range(26)])
        combo.setCurrentIndex(0)
        combo.showPopup()
        app.processEvents()
        long_pop = combo.view().window()
        long_image = long_pop.grab().toImage()
        long_width, long_height = long_image.width(), long_image.height()
        if not long_pop.mask().isEmpty():
            failures.append("长列表下拉弹层仍在使用 1-bit 窗口遮罩")
        for label, x, y in (("左上", 0, 0), ("右上", long_width - 1, 0),
                            ("左下", 0, long_height - 1),
                            ("右下", long_width - 1, long_height - 1)):
            alpha = long_image.pixelColor(x, y).alpha()
            if alpha > 8:
                failures.append(f"长列表下拉弹层{label}角没有透明：alpha={alpha}")
        for label, box in (("左下", (0, long_height - 16, 16, long_height)),
                           ("右下", (long_width - 16, long_height - 16,
                                    long_width, long_height))):
            partial = _popup_partial_pixels(long_image, box)
            if partial < 6:
                failures.append(f"长列表下拉弹层{label}圆角没有抗锯齿：部分透明像素={partial}")
        if combo.view().grab().toImage().pixelColor(1, 1).alpha() != 0:
            failures.append("长列表下拉的滚动指示条盖住了透明列表")
    finally:
        theme.palette = original_palette
        if combo is not None:
            try:
                combo.hidePopup()
            except Exception:  # noqa: BLE001, S110 - 测试收尾不能掩盖断言
                pass
            combo.close()
            combo.deleteLater()
            app.processEvents()


def _arrow_light_pixels(image) -> int:
    count = 0
    for y in range(image.height()):
        for x in range(max(0, image.width() - 30), image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() > 200 and min(color.red(), color.green(), color.blue()) > 140:
                count += 1
    return count


def check_panel_combo_arrow(app, failures: list) -> None:
    """主窗口设置下拉的箭头：暗色底上必须用主题浅色，而不是近黑 down.svg。"""
    original_palette = theme.palette
    theme.palette = _stub_palette(SENTINEL)
    window = None
    try:
        from console_layout import _panel_combo
        from console_widgets import NoWheelCombo, install_rounded_popup

        down_icon = os.path.join(ROOT, "assets", "icons", "down.svg").replace("\\", "/")
        panel_qss = (
            f"QWidget{{background:{SENTINEL['card']};color:{SENTINEL['text']};}}"
            f"QComboBox{{background:{SENTINEL['card']};color:{SENTINEL['text']};"
            f"border:1px solid {SENTINEL['border']};border-radius:8px;"
            "padding:0 26px 0 10px;font-size:12pt;min-height:28px;}"
            "QComboBox::drop-down{border:none;width:22px;"
            "subcontrol-origin:padding;subcontrol-position:center right;}"
            f"QComboBox::down-arrow{{image:url({down_icon});width:10px;height:10px;}}"
        )
        window = QWidget()
        window.setStyleSheet(panel_qss)
        combo = _panel_combo("选游戏")
        if not isinstance(combo, NoWheelCombo):
            failures.append("主窗口设置下拉没有复用 NoWheelCombo 的令牌箭头")
        install_rounded_popup(combo)
        combo.addItem("安静", "quiet")
        combo.addItem("正常", "normal")
        combo.setFixedHeight(32)
        changed = []
        combo.currentIndexChanged.connect(lambda *_args: changed.append(1))
        combo.setCurrentIndex(1)
        if combo.findData("normal") != 1 or combo.currentData() != "normal":
            failures.append("主窗口设置下拉的 addItem/itemData 语义被破坏")
        if not changed:
            failures.append("主窗口设置下拉的 currentIndexChanged 没有触发")
        if combo.toolTip() != "选游戏":
            failures.append("主窗口设置下拉的说明 tooltip 被选项文字覆盖")
        box = QVBoxLayout(window)
        box.addWidget(combo)
        window.show()
        app.processEvents()
        if combo.width() != 150:
            failures.append(f"主窗口设置下拉宽度不是 150：{combo.width()}")
        image = combo.grab().toImage()
        light = _arrow_light_pixels(image)
        if light < 4:
            failures.append(f"暗色主窗口下拉箭头不可辨：浅色像素={light}")
    finally:
        theme.palette = original_palette
        if window is not None:
            window.close()
            window.deleteLater()
            app.processEvents()


def main() -> int:
    app = QApplication.instance() or QApplication([])
    failures = []
    for group in settings_catalog.GROUPS:
        labels = [console_settings.label_for(key) for key in group["keys"]]
        if len(labels) != len(set(labels)):
            failures.append(f"{group['title']}内有同名但用途不同的设置")
    stepper = Stepper("mic.reply_per_minute", lambda *_args: None)
    stepper.show()
    app.processEvents()
    parts = (stepper.minus, stepper.value_edit, stepper.plus)
    if len({part.height() for part in parts}) != 1 or parts[0].height() != 32:
        failures.append("步进器按钮与输入框高度不一致：" + str([part.height() for part in parts]))
    if len({part.y() for part in parts}) != 1:
        failures.append("步进器没有水平同轴：" + str([part.y() for part in parts]))
    if not (stepper.minus.rect().right() < stepper.value_edit.x()
            < stepper.plus.x()):
        failures.append("数值不在加减按钮中间或存在遮挡")
    unit_label = getattr(stepper, "unit_label", None)
    if unit_label is not None:
        if not (stepper.value_edit.geometry().right() < stepper.plus.x()
                < unit_label.x()):
            failures.append("步进器 x 顺序必须是 数值 < 加 < 单位")
        parts = (stepper.minus, stepper.value_edit, stepper.plus, unit_label)
        if len({part.height() for part in parts}) != 1:
            failures.append("步进器 数值/加/单位 高度不一致")
        if len({part.y() for part in parts}) != 1:
            failures.append("步进器 数值/加/单位 没有垂直居中")
    stepper.deleteLater()

    button = standard_button("恢复本页默认")
    button.setStyleSheet(dialog_qss())
    button.ensurePolished()
    if button.height() != 32 or button.fontMetrics().horizontalAdvance(button.text()) + 26 > button.width():
        failures.append("标准按钮高度或套用 QSS 后的文字宽度不合适")
    button.deleteLater()

    check_theme_shell(app, failures)
    check_popup_rounding(app, failures)
    check_panel_combo_arrow(app, failures)

    theme_dialog = ThemeDialog(None, "#c5b250", 255, 18, "vinyl", "ghost", True)
    theme_dialog.show()
    app.processEvents()
    for _color, dot in theme_dialog._dots:
        if dot.width() != 20 or dot.height() != 20:
            failures.append(f"主题色点不是 20x20：{dot.width()}x{dot.height()}")
    for button in theme_dialog.findChildren(QPushButton):
        if button in [dot for _color, dot in theme_dialog._dots] or not button.text():
            continue
        if button.height() != 32:
            failures.append(f"主题按钮 {button.text()} 高度为 {button.height()}，不是 32")
        if button.fontMetrics().horizontalAdvance(button.text()) + 26 > button.width():
            failures.append(f"主题按钮 {button.text()} 的文字被裁切")
    float_buttons = list(theme_dialog._float_buttons.values())
    float_box = float_buttons[0].parentWidget()
    if any(button.geometry().right() > float_box.contentsRect().right() for button in float_buttons):
        failures.append("悬浮窗背景按钮超出容器，最右边会被裁切")
    theme_dialog.deleteLater()

    console_settings.get_json = lambda url, **kwargs: fake_get(url)
    console_settings.post_json = lambda url, payload: {"ok": True}
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        dialog = SettingsDialog(Host())
        dialog.show()
        if console_settings.label_for("chat.recall") != "主动发言":
            failures.append("设置页仍在使用历史功能名：" + console_settings.label_for("chat.recall"))
        for group in settings_catalog.GROUPS:
            for key in group["keys"]:
                if "挑梗聊" in console_settings.label_for(key):
                    failures.append(f"{key} 仍在使用历史功能名：{console_settings.label_for(key)}")
        rhythm_note = getattr(dialog, "rhythm_note", None)
        if rhythm_note is None:
            failures.append("设置页回复节奏缺少最终生效值说明")
        else:
            dialog.nav.setCurrentRow(1)
            app.processEvents()
            if rhythm_note.isHidden() or not rhythm_note.text():
                failures.append("回复节奏最终生效值说明不可见或为空")
        if dialog._controls["chat.min_gap"].high <= 600:
            failures.append("主动间隔步进器仍把上限截在 600 秒")
        frequency = dialog._controls["chat.frequency"]
        if not isinstance(frequency, console_settings.NoWheelCombo):
            failures.append("说话频率不是下拉菜单")
        elif {frequency.itemData(i) for i in range(frequency.count())} != {"quiet", "normal", "chatty"}:
            failures.append("说话频率没有恢复安静/正常/爱说三个选项")
        desktop_vendor = dialog._controls["desktop.asr_vendor"]
        xunfei_expected = any(item["wired"] and item["continuous"]
                              for item in asr_matrix.services("xunfei", "stream"))
        for index in range(desktop_vendor.count()):
            value = str(desktop_vendor.itemData(index) or "")
            if value != "xunfei":
                continue
            enabled = desktop_vendor.model().item(index).isEnabled()
            if enabled != xunfei_expected:
                failures.append(
                    f"电脑识别厂商的可用状态与矩阵不符：讯飞应{'可' if xunfei_expected else '不可'}选")
        for key, vendor in (("voice.asr_service", "xunfei"),
                            ("desktop.asr_service", "doubao")):
            combo = dialog._controls[key]
            for index in range(combo.count()):
                value = str(combo.itemData(index) or "")
                if value in ("", "auto"):
                    continue
                expected = bool(asr_matrix.capability(value)["wired"])
                enabled = combo.model().item(index).isEnabled()
                if enabled != expected:
                    failures.append(f"{key} 的 {value} 可选状态与接入状态不符")
        for page in range(dialog.nav.count()):
            dialog.nav.setCurrentRow(page)
            app.processEvents()
            for button in dialog.findChildren(QPushButton):
                if not button.isVisible() or not button.text():
                    continue
                if button.height() != 32:
                    failures.append(f"第 {page + 1} 页按钮 {button.text()} 高度为 {button.height()}，不是 32")
                if button.fontMetrics().horizontalAdvance(button.text()) + 26 > button.width():
                    failures.append(f"第 {page + 1} 页按钮 {button.text()} 的文字被裁切")
                siblings = [child for child in button.parentWidget().children()
                            if isinstance(child, type(button)) and child is not button]
                for sibling in siblings:
                    if not sibling.isVisible():
                        continue
                    if button.geometry().intersects(sibling.geometry()):
                        failures.append(f"第 {page + 1} 页按钮 {button.text()} 与同级按钮重叠")
        dialog.nav.setCurrentRow(2)
        app.processEvents()
        area = dialog.stack.currentWidget()
        if not isinstance(area, QScrollArea):
            failures.append("声音与识别页不是可滚动区域")
        elif getattr(dialog, "matrix_card", None) is None:
            failures.append("声音与识别页缺少能力矩阵卡")
        else:
            viewport = area.viewport().width()
            if area.horizontalScrollBar().maximum() > 0:
                failures.append("能力矩阵把页面撑出了横向滚动条")
            if viewport and dialog.matrix_card.width() > viewport:
                failures.append(
                    f"能力矩阵超过可用宽度：{dialog.matrix_card.width()} > {viewport}")
        dialog.deleteLater()
        app.processEvents()
    if failures:
        for item in sorted(set(failures)):
            print("  [失败]", item)
        return 1
    print("视觉尺寸测试通过：设置六页 / 步进器同轴 / 主题色点与按钮 / 无同级重叠 / "
          "下拉抗锯齿圆角 / 主窗口暗色箭头")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
