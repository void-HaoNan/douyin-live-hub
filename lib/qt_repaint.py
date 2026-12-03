"""安全重画：批量 `widget.update()` 会踩到的坑。

QListView/QTableView 这类 item view 的 `update()` 覆盖了 `QWidget.update()`，签名是
`update(QModelIndex)`，无参调用直接抛 `TypeError: QListView.update() takes exactly one
argument (0 given)`。批量重画时只要有一个 item view，就会把整个「换主题」流程打断——
2026-11-10 实机踩到：跟随封面换色到 `apply_theme()` 里的重画那一步抛异常，
`save_theme()` 还没执行，主题文件停在旧色，看起来就是「颜色不跟着换、还残留旧色」。

以后批量重画一律走这里：item view 刷 viewport，其余刷自身，单个失败不拖累别人。
"""

from __future__ import annotations

from PySide6.QtWidgets import QAbstractItemView


def repaint(widget) -> bool:
    """重画一个控件；item view 刷 viewport，其余刷自身。成功返回 True。"""
    try:
        if isinstance(widget, QAbstractItemView):
            viewport = widget.viewport()
            if viewport is not None:
                viewport.update()
            return True
        widget.update()
        return True
    except Exception:  # noqa: BLE001 - 单个控件刷不动不影响整窗换色
        return False


def repaint_all(widgets) -> int:
    """批量重画，返回成功的个数。"""
    count = 0
    for widget in widgets:
        if repaint(widget):
            count += 1
    return count
