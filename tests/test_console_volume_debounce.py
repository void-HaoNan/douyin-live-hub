"""音量滑杆防抖的专门回归测试（性能报告 P1-6）。

验三件事，都不碰真中台：
1. 连拖五格只发一次 /volume，且发的是最后那一格的值；
2. 上一次还没回包时又拖，不会并发多发，只记一笔「还要补一次」；
3. 第一发包回来后，补发的那一笔用最新值，总数正好两次。

不造 Console（真 Console 有退出钩子，会停掉线上直播行为和音乐），
只把 PlaybackMixin 的 set_volume/_flush_volume 绑到一个最小的假对象上。
"""
import json
import os
import sys
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from PySide6.QtCore import QCoreApplication, QObject

import console_mixins


class Harness(QObject):
    """只提供 set_volume/_flush_volume 需要的最小状态。"""

    set_volume = console_mixins.PlaybackMixin.set_volume
    _flush_volume = console_mixins.PlaybackMixin._flush_volume

    def __init__(self):
        super().__init__()
        self.requests = []          # (value, 完成回调)
        self.inflight = None        # 尚未回包的那一笔
        self._vol_target = None
        self._vol_timer = None
        self._vol_inflight = False
        self._vol_again = False
        self._vol_pending = 0.0

    def _run_bg(self, fn, on_done):
        """同步造请求、异步回包：把 done 存起来，由测试决定什么时候「回包」。"""
        result = fn()
        self.inflight = (result, on_done)

    def finish(self):
        result, on_done = self.inflight
        self.inflight = None
        on_done(result, None)


def pump(app, seconds):
    end = time.time() + seconds
    while time.time() < end:
        app.processEvents()
        time.sleep(0.005)


def main() -> int:
    app = QCoreApplication.instance() or QCoreApplication([])
    failures = []

    values = []

    def fake_urlopen(request, *args, **kwargs):
        payload = json.loads(request.data.decode("utf-8"))
        values.append(payload["value"])
        return _Response()

    class _Response:
        def read(self):
            return b'{"volume": 0.37}'

    real_urlopen = urllib.request.urlopen
    urllib.request.urlopen = fake_urlopen
    try:
        # 1) 连拖五格：只发一次，值是最后一格
        harness = Harness()
        for value in (10, 20, 30, 40, 50):
            harness.set_volume(value)
        pump(app, 0.6)
        if len(values) != 1:
            failures.append(f"连拖五格应该只发一次 /volume，实际 {len(values)} 次：{values}")
        elif values[0] != 0.5:
            failures.append(f"发出去的不是最后一格的值：{values[0]}")

        # 2) 回包前又拖两格：不并发，只多一次补发
        values.clear()
        harness = Harness()
        harness.set_volume(60)
        pump(app, 0.6)              # 第一次发出，卡在「未回包」
        if len(values) != 1:
            failures.append(f"第一发应该已发出，实际 {len(values)} 次")
        if harness._vol_inflight is not True:
            failures.append("第一发已发出，_vol_inflight 应为 True")
        harness.set_volume(70)
        harness.set_volume(80)
        pump(app, 0.6)              # 定时器到点，但还在飞行中 → 不该再发
        if len(values) != 1:
            failures.append(f"回包前不该并发多发，实际 {len(values)} 次：{values}")
        if harness._vol_again is not True:
            failures.append("回包前又拖，应记下「还要补一次」")
        harness.finish()            # 第一发回包 → 立刻补发最新值
        pump(app, 0.1)
        if len(values) != 2:
            failures.append(f"回包后应该补发一次，共两次，实际 {len(values)} 次：{values}")
        elif values[-1] != 0.8:
            failures.append(f"补发的不是最新值：{values[-1]}")
        if harness._vol_pending != 0.37:
            failures.append(f"回包里的实际音量没记下：{harness._vol_pending!r}")
    finally:
        urllib.request.urlopen = real_urlopen

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 音量防抖：连拖一次发、飞行中不并发、回包补最新值")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
