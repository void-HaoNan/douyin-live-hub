"""安全重画（1.1.100）：QListView 这类 item view 的 update() 不接受无参调用，
批量重画时必须跳过它们，否则会把换主题流程打断（2026-11-10 实机：主题文件停在旧色）。
"""

from __future__ import annotations

import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PySide6.QtWidgets import QApplication, QListView, QWidget

from lib import qt_repaint


def main() -> int:
    failures = []
    app = QApplication.instance() or QApplication([])  # noqa: F841 - 控件必须有 app
    view = QListView()
    plain = QWidget()

    if not qt_repaint.repaint(view):
        failures.append("item view 应刷 viewport 并返回 True")
    if not qt_repaint.repaint(plain):
        failures.append("普通控件应返回 True")
    if qt_repaint.repaint(object()):
        failures.append("非控件对象应返回 False（且不能抛异常）")

    count = qt_repaint.repaint_all([view, plain, object(), None])
    if count != 2:
        failures.append(f"repaint_all 应成功 2 个，实际 {count}")

    # 证明这条坑真实存在：直接无参 update() 会抛 TypeError，所以我们才要绕
    try:
        view.update()
        raised = False
    except TypeError:
        raised = True
    if not raised:
        failures.append("QListView.update() 居然能无参调用，这条防护可以删了")

    view.deleteLater()
    plain.deleteLater()

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("安全重画测试通过：item view 不再拖累批量重画，非控件对象不抛")
    return 0


if __name__ == "__main__":
    sys.exit(main())
