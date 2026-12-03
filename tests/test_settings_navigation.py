"""从设置页进入向导/主题时，未保存改动不能静默丢失。"""
from __future__ import annotations

import os
import sys
import tempfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from PySide6.QtWidgets import QApplication
from test_settings_dialog import Host, fake_get

import console_settings
from lib import settings


def main() -> int:
    app = QApplication.instance() or QApplication([])
    host = Host()
    opened = []
    host.open_setup_wizard = lambda: opened.append("wizard")
    console_settings.get_json = lambda url, **kwargs: fake_get(url)
    console_settings.post_json = lambda url, payload: {"ok": True}
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        dialog = console_settings.SettingsDialog(host)
        dialog.show()
        dialog.session.set("chat.min_gap", dialog.session.get("chat.min_gap") + 1)
        console_settings.confirm_dialog = lambda *args, **kwargs: False
        dialog._open_wizard()
        app.processEvents()
        if opened or not dialog.isVisible():
            failures = ["取消未保存确认后仍关闭设置或打开向导"]
        else:
            failures = []
        console_settings.confirm_dialog = lambda *args, **kwargs: True
        dialog._open_wizard()
        app.processEvents()
        if opened != ["wizard"] or dialog.isVisible():
            failures.append("确认放弃后没有正常进入向导")
        dialog.deleteLater()
        app.processEvents()
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("设置页导航测试通过：取消保留修改 / 确认后进入向导")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
