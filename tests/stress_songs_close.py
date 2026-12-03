"""复现「开合歌单弹窗就崩」：用真实歌单，反复打开→关闭。

用法：python tests/stress_songs_close.py [轮数]
崩溃栈会写到 data/songs_close_fault.log。
"""
import faulthandler
import json
import os
import sys
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

LOG = os.path.join(ROOT, "data", "songs_close_fault.log")
os.makedirs(os.path.dirname(LOG), exist_ok=True)
faulthandler.enable(open(LOG, "a", encoding="utf-8"))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import 控制台  # noqa: E402

ROUNDS = int(sys.argv[1]) if len(sys.argv) > 1 else 6


def load_songs():
    try:
        with urllib.request.urlopen("http://127.0.0.1:8897/ambient/songs", timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return data.get("songs") or [], str(data.get("name") or "")
    except Exception:
        return [], ""


def main():
    app = QApplication(sys.argv[:1])
    app.setQuitOnLastWindowClosed(False)
    songs, name = load_songs()
    print("歌单", name, len(songs), "首", flush=True)
    if not songs:
        return 1
    rounds = 0

    def one():
        nonlocal rounds
        rounds += 1
        dialog = 控制台.SongsDialog(None, name, songs)
        dialog.show()
        QTimer.singleShot(1500, dialog.reject)     # 模拟点「关闭」
        dialog.exec()
        dialog.deleteLater()
        print("第", rounds, "轮关闭完成", flush=True)
        if rounds >= ROUNDS:
            app.quit()
            return
        QTimer.singleShot(300, one)

    QTimer.singleShot(200, one)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
