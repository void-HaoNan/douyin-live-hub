from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["PYMSS_DATA_DIR"] = tmp
        try:
            from lib import notice_bus
        except ImportError as error:
            print(f"FAIL 提示总线尚不可导入：{type(error).__name__}: {error}")
            return 1

        notice = notice_bus.publish(
            "accepted", "《晴天》已排队", viewer_key="douyin:u1",
            command_id="cmd-1", queue_item_id="queue-1", speak=True)
        expected = {
            "kind": "accepted", "text": "《晴天》已排队",
            "viewer_key": "douyin:u1", "command_id": "cmd-1",
            "queue_item_id": "queue-1", "speak": True,
        }
        for key, value in expected.items():
            if notice.get(key) != value:
                failures.append(f"通知字段 {key}={notice.get(key)!r}，期望 {value!r}")
        if not notice.get("notice_id") or not notice.get("ts"):
            failures.append("通知缺少去重 ID 或时间戳")
        if notice.get("type") != "notice":
            failures.append(f"插件需要 type=notice：{notice}")
        received = []
        notice_bus.set_sink(received.append)
        notice_bus.publish("accepted", "订阅回调")
        if not received or received[-1].get("text") != "订阅回调":
            failures.append("中台订阅回调没有收到通知")
        notice_bus.set_sink(None)

        path = Path(tmp) / "notices.jsonl"
        try:
            rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
        except (OSError, ValueError) as error:
            failures.append(f"通知没有可靠落到 notices.jsonl：{error}")
            rows = []
        if len(rows) != 2 or rows[0].get("notice_id") != notice.get("notice_id"):
            failures.append(f"通知落盘内容不正确：{rows}")

        for kind in ("balance", "balance_refresh", "rate_limit", "balance_batch"):
            silent = notice_bus.publish(kind, "只显示文字", speak=True)
            if silent.get("speak") is not False:
                failures.append(f"{kind} 必须强制静音")

        text = notice_bus.failure_text({"available": 2, "reserved": 1})
        for phrase in ("没有消耗次数", "剩余 2 次", "另有 1 次正在排队"):
            if phrase not in text:
                failures.append(f"失败提示缺少 {phrase!r}：{text}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("提示总线测试通过：结构 / 落盘 / 静音类型 / 失败余额")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
