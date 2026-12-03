"""上下文分模块测试：四块独立预算、固定顺序、过期/不相关整块不出现。

不连网、不起服务：直接替换 live_context 里的输入源（事件、屏幕、电脑声音、模型判定）。
"""
from __future__ import annotations

import os
import sys
import time
from collections import deque

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import live_context


def setup(screen="屏幕上在打boss", desktop="视频里在讲剧情", verdicts=None,
          mic_text="我们先打个boss", danmaku=("观众甲：这个怎么打", "观众乙：主播牛")):
    """铺一份固定的现场：屏幕、电脑声音、主播一句、两条弹幕。"""
    now = time.time()
    events = deque()
    if mic_text:
        events.append({"id": "mic:1", "kind": "mic", "who": "主播",
                       "text": mic_text, "at": now - 1})
    for index, one in enumerate(danmaku):
        who, _, text = one.partition("：")
        events.append({"id": f"chat:{index}", "kind": "danmaku", "who": who,
                       "text": text, "at": now - 2})
    with live_context._LOCK:
        live_context._EVENTS.clear()
        live_context._EVENTS.extend(events)

    live_context._screen_now = lambda: (screen, now - 3)
    live_context._desktop_now = lambda: (desktop, now - 3)
    if verdicts is None:
        verdicts = {"screen": True, "desktop": True}
    live_context._verdicts = lambda *args, **kwargs: (verdicts, "rule")
    return now


def kinds(result: dict) -> list[str]:
    return [block["kind"] for block in result.get("blocks") or []]


def main() -> int:
    failures: list[str] = []

    # 1) 四块齐全、顺序固定、标签正确
    now = setup()
    result = live_context.build(now=now, view="mic")
    if kinds(result) != ["danmaku", "screen", "desktop"]:
        failures.append(f"块顺序不对：{kinds(result)}")
    tags = [block["tag"] for block in result["blocks"]]
    if tags[0] != "弹幕":
        failures.append(f"第一块应是「弹幕」，实际 {tags[0]!r}")
    if tags[1] != "屏幕":
        failures.append(f"第二块应是「屏幕」，实际 {tags[1]!r}")
    if not tags[2].startswith("电脑"):
        failures.append(f"第三块应是「电脑声音/电脑在放」，实际 {tags[2]!r}")
    if any(block["kind"] == "mic" for block in result["blocks"]):
        failures.append("上下文里不该有麦克风块（直连语音，会自己回自己）")
    summary = result["summary"]
    for tag in ("【弹幕】", "【屏幕】", "【电脑"):
        if tag not in summary:
            failures.append(f"摘要缺少块标签 {tag}：{summary!r}")
    if "；主播刚说" in summary:
        failures.append("摘要里还残留旧的拼接格式")

    # 2) 屏幕过期 → 块还在，但写占位
    live_context._screen_now = lambda: ("屏幕上在打boss", time.time() - 999)
    result = live_context.build(now=now, view="mic")
    screen_block = next(b for b in result["blocks"] if b["kind"] == "screen")
    if not screen_block["text"].startswith("（"):
        failures.append(f"屏幕过期应写占位，实际 {screen_block['text']!r}")

    # 3) 电脑声音判不相关 → 块还在，但写占位
    setup(verdicts={"screen": True, "desktop": False})
    result = live_context.build(now=now, view="mic")
    desktop_block = next(b for b in result["blocks"] if b["kind"] == "desktop")
    if not desktop_block["text"].startswith("（"):
        failures.append(f"电脑声音不相关应写占位，实际 {desktop_block['text']!r}")

    # 4) 每块独立截断：屏幕超长只截到 120，不影响其它块
    setup(screen="屏" * 400)
    result = live_context.build(now=now, view="mic")
    screen_block = next(block for block in result["blocks"] if block["kind"] == "screen")
    if len(screen_block["text"]) > live_context.BLOCK_LIMITS["screen"]:
        failures.append(f"屏幕块超预算：{len(screen_block['text'])}")
    if "danmaku" not in kinds(result):
        failures.append("屏幕块被截断后，弹幕块不该消失")

    # 5) 主播那条会话：弹幕块标「背景，别主动回应」（防同一条弹幕被两条会话各回一次）
    setup()
    result = live_context.build(now=now, view="mic")
    danmaku_block = next(block for block in result["blocks"] if block["kind"] == "danmaku")
    if "背景" not in danmaku_block["text"]:
        failures.append(f"主播视角的弹幕块缺少背景提示：{danmaku_block['text']!r}")
    if result["summary"].startswith("（背景"):
        failures.append("背景提示不该放在整段摘要开头")

    # 6) 观众那条会话也是固定四块（用户要求固定结构）
    setup()
    result = live_context.build(now=now, view="live")
    if kinds(result) != ["danmaku", "screen", "desktop"]:
        failures.append(f"view=live 也应固定三块，实际 {kinds(result)}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"上下文分块测试：{len(failures)} 项失败")
        return 1
    print("上下文分块测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
