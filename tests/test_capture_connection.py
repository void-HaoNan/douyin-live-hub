from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import capture_supervisor
import douyin_capture


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        capture_supervisor.DATA = tmp
        status = capture_supervisor.status_path("douyin")
        with open(status, "w", encoding="utf-8") as handle:
            json.dump({"pid": 123, "alive": True, "connected": True, "at": time.time(),
                       "last_error": "", "phase": "connected"}, handle)
        with mock.patch.object(capture_supervisor, "alive", return_value=True), \
                mock.patch.object(capture_supervisor, "_read_pid", return_value=123), \
                mock.patch.object(capture_supervisor, "hung", return_value=False):
            row = capture_supervisor.state()["douyin"]
            if not row.get("connected"):
                failures.append(f"真实握手成功应显示已连接：{row}")
        with mock.patch.object(capture_supervisor, "alive", return_value=True), \
                mock.patch.object(capture_supervisor, "_read_pid", return_value=456), \
                mock.patch.object(capture_supervisor, "hung", return_value=False):
            row = capture_supervisor.state()["douyin"]
            if row.get("connected"):
                failures.append(f"旧进程状态不能让新进程显示已连接：{row}")

        class FakeProcess:
            def kill(self):
                return None
            def wait(self, timeout=0):
                return 0

        with mock.patch.object(capture_supervisor, "alive", return_value=True), \
                mock.patch.object(capture_supervisor, "_read_pid", return_value=123), \
                mock.patch("psutil.Process", return_value=FakeProcess()):
            capture_supervisor.kill("douyin")
        stopped = capture_supervisor.status("douyin")
        if stopped.get("connected") or stopped.get("alive") or stopped.get("phase") != "stopped":
            failures.append(f"停止后不能保留连接中状态：{stopped}")
        if capture_supervisor._read_pid("douyin"):
            failures.append("停止后 pid 文件未清理")

        states = iter(({"alive": True, "connected": False}, {"alive": True, "connected": True}))
        with mock.patch.object(capture_supervisor, "state", side_effect=lambda: {"douyin": next(states)}), \
                mock.patch.object(capture_supervisor.time, "sleep", lambda _seconds: None):
            if not capture_supervisor.wait_connected("douyin", timeout=2):
                failures.append("重连应等到真实握手后再报成功")

    with tempfile.TemporaryDirectory() as tmp:
        douyin_capture.STATUS_FILE = os.path.join(tmp, "status.json")
        health = {"connected": True, "phase": "connected", "last_error": "",
                  "last_event_at": 123.0, "last_open_at": 100.0, "cookie_fields": 80}
        with mock.patch.object(douyin_capture.capture_ws, "health", return_value=health):
            douyin_capture._write_status(7)
        with open(douyin_capture.STATUS_FILE, encoding="utf-8") as handle:
            status = json.load(handle)
        for key, expected in (("connected", True), ("phase", "connected"),
                              ("last_event_at", 123.0), ("cookie_fields", 80), ("messages", 7)):
            if status.get(key) != expected:
                failures.append(f"状态文件 {key} 错误：{status}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("采集状态测试通过：真实连接、进程匹配、停止清理、重连等待与心跳")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
