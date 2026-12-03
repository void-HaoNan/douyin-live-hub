"""事件写入格式回归测试：抖音四条写入路径都必须带 type 和 source。

为什么要有这条：2026-11-06 排查「抖音收不到弹幕」时，按 source=douyin 统计
events.jsonl 只数到进场、零条聊天，误判成采集坏了；实际是 _parseChatMsg 写事件
时漏了 source，一千三百多条聊天被自己的过滤条件吃掉。同类漏写还留在
_parseSocialMsg（关注事件至今没有 source，实测 7 条全是无来源）。
这个文件把四条写入路径真跑一遍：缺 type 或缺 source 就失败。

只碰临时目录：EVENTS/affinity 都换掉，不写项目自己的 data/。

跑法：
    python -X utf8 tests/test_event_record.py
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import capture_ws

failures = []


def check(name, condition, detail=""):
    print(("PASS " if condition else "FAIL ") + name + ((" " + str(detail)) if detail else ""))
    if not condition:
        failures.append(name)


def _build_payloads():
    from protobuf.douyin import ChatMessage, GiftMessage, MemberMessage, SocialMessage

    chat = ChatMessage()
    chat.user.nick_name = "测试观众"
    chat.user.id = 12345  # protobuf 里是 int64，传字符串会在序列化时炸
    chat.content = "这歌好听"

    enter = MemberMessage()
    enter.user.nick_name = "进场观众"

    gift = GiftMessage()
    gift.common.msg_id = 987654
    gift.user.nick_name = "送礼观众"
    gift.user.id = 12345
    gift.gift.name = "小心心"
    gift.gift.diamond_count = 1
    gift.combo_count = 3

    follow = SocialMessage()
    follow.user.nick_name = "关注观众"
    follow.action = 1

    return {
        "chat": (chat.SerializeToString(), "测试观众", "这歌好听"),
        "enter": (enter.SerializeToString(), "进场观众", ""),
        "gift": (gift.SerializeToString(), "送礼观众", ""),
        "follow": (follow.SerializeToString(), "关注观众", ""),
    }


def main() -> int:
    if not capture_ws.VENDOR:
        print("跳过：没找到 DouyinLiveWebFetcher，无法构造真实 protobuf 载荷")
        return 0

    try:
        payloads = _build_payloads()
    except Exception as error:  # noqa: BLE001 - 库缺失就说清楚，别报成假失败
        print(f"跳过：protobuf 消息构造不了（{type(error).__name__}: {error}）")
        return 0

    with tempfile.TemporaryDirectory() as tmp:
        real_events, real_affinity = capture_ws.EVENTS, capture_ws.affinity
        capture_ws.EVENTS = os.path.join(tmp, "events.jsonl")
        capture_ws.affinity = None  # 别把测试观众写进真实的好感度表
        try:
            fetcher = capture_ws.RelayFetcher("722967869145")
            noise = io.StringIO()
            with contextlib.redirect_stdout(noise):
                fetcher._parseChatMsg(payloads["chat"][0])
                fetcher._parseMemberMsg(payloads["enter"][0])
                fetcher._parseGiftMsg(payloads["gift"][0])
                fetcher._parseSocialMsg(payloads["follow"][0])
            with open(capture_ws.EVENTS, encoding="utf-8") as handle:
                records = [json.loads(line) for line in handle if line.strip()]
        finally:
            capture_ws.EVENTS, capture_ws.affinity = real_events, real_affinity

    check("四条路径都写了事件", len(records) == 4, [r.get("type") for r in records])
    by_type = {str(item.get("type") or ""): item for item in records}
    check("类型齐全 chat/enter/gift/follow",
          set(by_type) == {"chat", "enter", "gift", "follow"}, sorted(by_type))

    for kind in ("chat", "enter", "gift", "follow"):
        record = by_type.get(kind) or {}
        check(f"{kind} 带 source=douyin", record.get("source") == "douyin", record.get("source"))
        check(f"{kind} 带 ts", float(record.get("ts") or 0) > 0)

    chat_record = by_type.get("chat") or {}
    check("chat 的昵称和正文没写反",
          (chat_record.get("nickname"), chat_record.get("text"))
          == (payloads["chat"][1], payloads["chat"][2]),
          (chat_record.get("nickname"), chat_record.get("text")))
    gift_record = by_type.get("gift") or {}
    check("礼物事件带稳定 UID", gift_record.get("user_id") == "12345", gift_record)
    check("礼物事件带原生 event_id", gift_record.get("event_id") == "douyin:gift:987654",
          gift_record.get("event_id"))
    check("礼物单价与数量分开", (gift_record.get("unit_value"), gift_record.get("quantity")) == (1, 3),
          gift_record)
    check("礼物总价只乘一次", gift_record.get("total_value") == 3, gift_record)

    if failures:
        print("\n失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("\n事件格式测试通过：chat/enter/gift/follow 都带 type + source")
    return 0


if __name__ == "__main__":
    sys.exit(main())
