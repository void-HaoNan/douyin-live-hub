"""设置编辑会话：校验、脏状态、批量落盘与派生档位。"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings
from lib.settings_session import SettingsSession


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}

        session = SettingsSession()
        try:
            session.set("voice.mic_silence", -1)
        except ValueError:
            pass
        else:
            failures.append("越界数值没有被拒绝")
        if session.changed_keys():
            failures.append("非法值进入了待保存列表")

        session.set("voice.context_profile", "minimal")
        session.set("voice.latency_profile", "low")
        with mock.patch("lib.settings.os.replace", wraps=os.replace) as replaced:
            changed = session.save()
        if len(replaced.call_args_list) != 1:
            failures.append(f"多项保存写了 {len(replaced.call_args_list)} 次文件，应只写一次")
        for key in ("voice.direct_context", "live.total_chars", "live.context_minutes",
                    "mic.burst_silence"):
            if key not in changed:
                failures.append(f"派生变化未计入保存结果：{key}")
        expected = {"voice.direct_context": 8, "live.danmaku_count": 4,
                    "live.danmaku_chars": 40, "live.screen_chars": 24,
                    "live.total_chars": 220, "live.context_minutes": 0,
                    "mic.burst_silence": 1.0}
        for key, value in expected.items():
            if settings.get(key) != value:
                failures.append(f"{key} 应为 {value}，实际 {settings.get(key)}")
        if session.changed_keys():
            failures.append("保存后仍显示未保存")

        session.set("live.total_chars", 333)
        if session.get("voice.context_profile") != "custom":
            failures.append("手改上下文细项没有切到自定义")
        session.set("mic.burst_silence", 2.2)
        if session.get("voice.latency_profile") != "custom":
            failures.append("手改延迟细项没有切到自定义")
        session.save()
        if settings.get("live.total_chars") != 333:
            failures.append("自定义上下文没有保存")
        if settings.get("mic.burst_silence") != 2.2:
            failures.append("自定义延迟没有保存")

        before = os.path.getmtime(settings.FILE)
        if session.save():
            failures.append("没有变化时不应再次写盘")
        if os.path.getmtime(settings.FILE) != before:
            failures.append("没有变化时文件仍被改写")
        with open(settings.FILE, encoding="utf-8") as handle:
            stored = json.load(handle)
        if stored.get("voice.context_profile") != "custom":
            failures.append("自定义上下文档位没有落盘")

        session.reset(["voice.context_profile", "voice.direct_context", "live.total_chars"])
        if session.get("voice.context_profile") != "balanced":
            failures.append("恢复本页默认后，上下文档位被误切成自定义")
        if session.get("voice.direct_context") != 20 or session.get("live.total_chars") != 480:
            failures.append("恢复本页默认没有恢复派生细项")
        session.save()
        if settings.get("voice.context_profile") != "balanced":
            failures.append("恢复默认没有正确落盘")
    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("设置会话测试通过：校验 / 一次落盘 / 精简上下文 / 自定义延迟 / 无变化不写盘")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
