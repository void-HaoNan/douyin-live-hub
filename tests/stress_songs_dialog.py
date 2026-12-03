"""抽歌单弹窗的崩溃复现：反复打开、加载封面、点选、关闭。

用法：python tests/stress_songs_dialog.py
崩溃时 data/console_fault.log 会有栈（控制台里已开 faulthandler，这里也开一份）。
"""
import faulthandler
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.chdir(ROOT)

LOG = os.path.join(ROOT, "data", "songs_dialog_fault.log")
os.makedirs(os.path.dirname(LOG), exist_ok=True)
faulthandler.enable(open(LOG, "a", encoding="utf-8"))

from PySide6.QtCore import QTimer  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import 控制台  # noqa: E402


def fake_songs(n=120):
    return [{"id": str(i), "name": f"测试歌曲 {i}",
             "cover": "https://p1.music.126.net/6vt_lU8yaGAaQTnq1XKQPw==/109951168916979233.jpg?param=80y80"}
            for i in range(n)]


def main():
    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)   # 否则关掉第一个弹窗事件循环就退出了
    songs = fake_songs()
    rounds = 0

    def one_round():
        nonlocal rounds
        rounds += 1
        dialog = 控制台.SongsDialog(None, "压测歌单", songs)
        dialog.show()

        def pick():
            dialog.picked = songs[rounds % len(songs)]
            dialog.accept()

        QTimer.singleShot(700, pick)
        dialog.exec()
        dialog.deleteLater()
        print("第", rounds, "轮完成", flush=True)
        if rounds >= 12:
            app.quit()
            return
        QTimer.singleShot(120, one_round)

    QTimer.singleShot(200, one_round)
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
