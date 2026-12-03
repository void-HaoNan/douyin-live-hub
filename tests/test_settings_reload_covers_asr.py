"""识别设置保存后必须真正调用 /mic/reload，不能只在界面上显示成功。"""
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
    calls = []
    console_settings.get_json = lambda url, **kwargs: fake_get(url)
    console_settings.post_json = lambda url, payload: calls.append(url) or {"ok": True}
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        dialog = console_settings.SettingsDialog(Host())
        dialog._sync_after_save(["voice.asr_mode"], {"mode": "douyin", "douyin_room": "123", "bilibili_room": ""}, False)
        dialog.deleteLater()
        app.processEvents()
    if not any(url.endswith("/mic/reload") for url in calls):
        print("失败：识别模式保存后没有调用 /mic/reload，实际请求：", calls)
        return 1
    print("PASS 识别相关设置保存后会重开麦克风")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
