# -*- coding: utf-8 -*-
"""控制台开关测试（无窗口模式）：不点鼠标，直接驱动开关，确认真的落盘、重启能读回。

跑法：
    python -X utf8 tests/test_reply_mode.py

纪律：这个测试会调 set_reply_voice()，那个开关会 POST /tts/power 去真的开关语音合成。
所以测试自己起一个假接口顶替中台，绝不连 8897——2026-11-03 就是因为没隔离，
跑测试把正在直播的语音合成服务关掉了。
"""
from __future__ import annotations

import http.server
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for _path in (HERE, os.path.join(HERE, "services")):
    if os.path.isdir(_path):
        sys.path.insert(0, _path)


def _console_path() -> str:
    """运行时目录直接有控制台.py；仓库里它在 services/ 下。"""
    for candidate in (os.path.join(HERE, "控制台.py"),
                      os.path.join(HERE, "services", "控制台.py")):
        if os.path.isfile(candidate):
            return candidate
    raise SystemExit("找不到 控制台.py")


def load_console():
    path = _console_path()
    spec = importlib.util.spec_from_file_location("console_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _StubHub(http.server.BaseHTTPRequestHandler):
    """只认 /tts/power，回 ok；不碰真实服务。"""

    def do_POST(self):  # noqa: N802 - http.server 命名
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        body = json.dumps({"ok": True}).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args):
        pass


def start_stub() -> http.server.HTTPServer:
    server = http.server.HTTPServer(("127.0.0.1", 0), _StubHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def wait_status(app, window, needle: str, timeout: float = 8.0) -> str:
    """等后台线程把状态栏写出来（开关是异步的，以前这里直接读，读到的是中间态）。"""
    end = time.time() + timeout
    while time.time() < end:
        app.processEvents()
        text = window.status.text()
        if needle in text:
            return text
        time.sleep(0.02)
    return window.status.text()


def main() -> int:
    from PySide6.QtWidgets import QApplication

    module = load_console()
    app = QApplication.instance() or QApplication([])
    failures = []
    server = start_stub()

    try:
        with tempfile.TemporaryDirectory() as tmp:
            # 开关状态现在只有一份：设置注册表。测试把它指到临时目录，别碰真实 data/
            from lib import settings as store
            store.DATA_DIR = tmp
            store.FILE = os.path.join(tmp, "settings.json")
            store._cache["mtime"] = None
            store._cache["data"] = {}
            stub_url = f"http://127.0.0.1:{server.server_port}"
            module.QUEUE = stub_url
            # 方法分组搬到 mixin 之后，中台地址读的是 console_state 里那一份（P7 第 4 步），
            # 两边都指到假服务器，测试才真的在测「发出去的请求」
            import console_state

            console_state.QUEUE = stub_url
            console_state.MEDIA = stub_url

            def saved_voice():
                with open(store.FILE, "r", encoding="utf-8") as handle:
                    return json.load(handle).get("voice.reply")

            window = module.Console()
            if window.reply_voice.isChecked() is not True:
                failures.append("没有状态文件时应默认语音（开关为开）")

            # 关：落盘 false，开关状态跟着变，状态栏读回真实值（也证明 self.status 真的存在）
            window.set_reply_voice(False)
            saved = saved_voice()
            if saved is not False:
                failures.append(f"关掉后注册表应为 voice.reply=false，实际 {saved}")
            if window.reply_voice.isChecked() is not False:
                failures.append("关掉后开关视觉状态没变")
            status = wait_status(app, window, "已生效")
            if "已生效" not in status or "关" not in status:
                failures.append(f"状态栏没读回真实状态，实际 {status!r}")

            # 打开：落盘 true
            window.set_reply_voice(True)
            saved = saved_voice()
            if saved is not True:
                failures.append(f"打开后注册表应为 voice.reply=true，实际 {saved}")
            status = wait_status(app, window, "已生效")
            if "已生效" not in status or "开" not in status:
                failures.append(f"打开后状态栏没读回真实状态，实际 {status!r}")

            # 重启控制台要能读回真实状态（不是每次都默认开）
            module.save_reply_voice(False)
            if module.load_reply_voice() is not False:
                failures.append("重新读取时没拿到关闭状态")
            window.close()
            again = module.Console()
            if again.reply_voice.isChecked() is not False:
                failures.append("新开窗口没按已保存的状态显示")
            again.close()
    finally:
        store.DATA_DIR = os.path.join(HERE, "data")
        store.FILE = os.path.join(HERE, "data", "settings.json")
        store._cache["mtime"] = None
        store._cache["data"] = {}
        server.shutdown()
        app.processEvents()

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("控制台开关测试通过：默认/关闭/打开/重启读回")
    return 0


if __name__ == "__main__":
    sys.exit(main())
