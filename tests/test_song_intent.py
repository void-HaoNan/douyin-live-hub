"""点歌意图层单测：清洗、找点歌词、取歌名、拒绝原因。不连中台、不碰队列。

跑法：
    python -X utf8 tests/test_song_intent.py

这些用例都是从实测来的（data/runtime.log 的 [点歌] 拒绝、data/events.jsonl 的弹幕原话），
改名表或改判断时先跑这个，别拿真实直播间试。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib import song_intent

# (原话, 来源, 调用方给的名字, 期望 action, 期望歌名, 期望 reason)
CASES = [
    # 正常点歌：三种说法都要认
    ("点歌 晴天", "douyin", "", "original", "晴天", "ok"),
    ("唱永世歌", "douyin", "", "cover", "永世歌", "ok"),
    ("想听晴天", "mic", "", "original", "晴天", "ok"),
    ("放一首晴天", "douyin", "", "original", "晴天", "ok"),
    ("唱 after 17", "douyin", "", "cover", "after 17", "ok"),
    # 实测被误拒的两种：平台装饰、句首带称呼
    ("大肥鱼，我要点歌无人之境[看]", "douyin", "", "original", "无人之境", "ok"),
    ("【直播间】米塔：点歌 东南苦行山", "douyin", "", "original", "东南苦行山", "ok"),
    ("点歌：晴天", "douyin", "", "original", "晴天", "ok"),
    # 聊天不能被当成点歌
    ("今天天气真好", "douyin", "", "ignore", "", "no-command-word"),
    ("随便聊聊", "douyin", "", "ignore", "", "no-command-word"),
    ("今天唱得真好", "douyin", "", "ignore", "", "not-song-name"),
    ("唱歌是不是需要显卡[捂脸]", "douyin", "", "ignore", "", "not-song-name"),
    ("把放500人的群里放一整天", "douyin", "", "ignore", "", "no-command-word"),
    ("会不会唱歌", "douyin", "", "ignore", "", "not-song-name"),
    ("唱歌需要什么", "douyin", "", "ignore", "", "not-song-name"),
    ("我还剩几次唱歌", "douyin", "", "query", "", "balance-query"),
    ("查询唱歌次数", "douyin", "", "query", "", "balance-query"),
    # 有点歌词没说歌名：问一句，别乱排
    ("点歌", "douyin", "", "ask", "", "no-song-name"),
    ("想听什么歌", "douyin", "", "ignore", "", "not-song-name"),
    # 空原话
    ("", "douyin", "", "ignore", "", "missing-text"),
    # 明确动作来源免检（控制台/背景歌单/脚本）
    ("", "console", "晴天", "original", "晴天", "trusted-source"),
    ("随便聊聊", "ambient", "晴天", "original", "晴天", "trusted-source"),
    # 调用方给的名字优先：插件纠错后的歌名不能被文本里猜出来的覆盖
    ("点歌 你的酒馆对我打了洋", "douyin", "你的酒馆对我打了烊", "original",
     "你的酒馆对我打了烊", "ok"),
    # 歌名太长
    ("点歌 " + "长" * 40, "douyin", "", "ignore", "", "song-too-long"),
]


def main() -> int:
    failures = []

    for text, source, song, action, name, reason in CASES:
        got = song_intent.decide(text, source, song)
        label = f"{source or '-'}|{text[:24]}"
        if got["action"] != action:
            failures.append(f"{label}：action 应为 {action}，实际 {got['action']}（{got['reason']}）")
        if got["song"] != name:
            failures.append(f"{label}：song 应为 {name!r}，实际 {got['song']!r}")
        if got["reason"] != reason:
            failures.append(f"{label}：reason 应为 {reason}，实际 {got['reason']}")
        if action == "cover" and got["mode"] != "cover":
            failures.append(f"{label}：说唱要给 mode=cover，实际 {got['mode']!r}")

    # 清洗：房名/昵称/表情标签都去掉，点歌词后面的内容原样保留
    cleaned = {
        "【直播间】米塔：点歌 晴天[看]": "点歌 晴天",
        "大肥鱼：唱 晴天": "唱 晴天",
        "点歌：晴天": "点歌：晴天",
        "  《晴天》  ": "晴天",
    }
    for raw, want in cleaned.items():
        got = song_intent.clean_text(raw)
        if got != want:
            failures.append(f"clean_text({raw!r}) 应为 {want!r}，实际 {got!r}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print(f"点歌意图层测试通过：{len(CASES)} 个用例 + {len(cleaned)} 个清洗用例")
    return 0


if __name__ == "__main__":
    sys.exit(main())
