"""现场汇总（live_context）的规则测试：窗口、去重、预算、优先级、模型结论优先。

跑法：
    python -X utf8 tests/test_live_context.py

不联网、不连中台：屏幕和电脑声音换成假的，模型判断函数换成空的（等价于「模型还没回来」），
规则结论就应该是唯一来源，断言因此是确定的。
"""
from __future__ import annotations

import json
import os
import sys
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import live_context as ctx

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def line(kind: str, who: str, text: str, at: float) -> str:
    return json.dumps({"type": kind, "nickname": who, "text": text, "ts": at},
                      ensure_ascii=False)


def fresh_setup(now: float, screen: tuple[str, float] = ("", 0.0),
                desktop: tuple[str, float] = ("", 0.0)) -> None:
    """每个用例都从干净状态开始，并把两路背景换成指定的假数据。"""
    ctx.reset()
    ctx._screen_now = lambda: screen
    ctx._desktop_now = lambda: desktop
    ctx._request_judge = lambda *args, **kwargs: None   # 模型这轮不参与


def case_dedupe() -> None:
    print("[1] 同一条消息只出现一次")
    now = time.time()
    fresh_setup(now)
    raw = line("chat", "观众甲", "这个怎么打", now)
    ctx.feed(raw)
    ctx.feed(raw)                 # 重连补播：同一条再来一遍
    ctx.feed(line("chat", "观众甲", "这个怎么打", now + 3))   # ts 变了，内容还是同一条
    items = ctx.recent(10)
    check("只留 1 条", len(items) == 1, f"实际 {len(items)} 条：{[i['text'] for i in items]}")


def case_all_four() -> None:
    print("[2] 四条输入同时有，能合成一份现场")
    now = time.time()
    fresh_setup(now, screen=("游戏里正在打 boss，血条过半", now - 3),
                desktop=("背景音乐在放周杰伦的歌", now - 5))
    ctx.feed(line("chat", "雨曦qwq", "这个 boss 怎么打", now - 8))
    ctx.feed(line("chat", "观众乙", "这歌叫什么名字", now - 4))
    ctx.feed(line("mic", "主播", "这个怪得先躲一下", now - 2))
    data = ctx.build(now)
    kinds = [item["kind"] for item in data["items"]]
    check("含弹幕", kinds.count("danmaku") == 2, str(kinds))
    check("含主播语音", "mic" in kinds or data["mic_active"], f"mic_active={data['mic_active']}")
    check("含屏幕", "screen" in kinds, str(data["sources"]))
    check("含电脑声音", "desktop" in kinds, str(data["sources"]))
    check("摘要有内容", bool(data["summary"]), data["summary"])
    check("摘要在预算内", len(data["summary"]) <= data["budget"]["limit"], str(len(data["summary"])))


def case_screen_stale() -> None:
    print("[3] 屏幕描述过期就不带")
    now = time.time()
    fresh_setup(now, screen=("400 秒前的画面：在打游戏", now - 400))
    ctx.feed(line("chat", "观众甲", "这个怎么打", now - 2))
    data = ctx.build(now)
    check("不带屏幕", "screen" not in [item["kind"] for item in data["items"]], str(data["sources"]))
    check("来源标 stale", data["sources"].get("screen") == "stale", str(data["sources"]))
    check("dropped 说明原因", any("过期" in item for item in data["dropped"]), str(data["dropped"]))


def case_mic_priority() -> None:
    print("[4] 主播正在说话时弹幕降优先级")
    now = time.time()
    fresh_setup(now)
    ctx.feed(line("mic", "主播", "我跟你们说个事", now - 5))
    ctx.feed(line("chat", "观众甲", "在听", now - 3))
    data = ctx.build(now)
    danmaku = [item for item in data["items"] if item["kind"] == "danmaku"]
    check("mic_active 为真", data["mic_active"] is True, str(data["mic_active"]))
    check("弹幕标 low", all(item["priority"] == "low" for item in danmaku), str(danmaku))
    check("主播在说话标记", bool(data["mic_active"]), data["summary"])

    print("[4b] 主播 20 秒没说话就不再降优先级")
    fresh_setup(now)
    ctx.feed(line("mic", "主播", "我说完了", now - 20))
    ctx.feed(line("chat", "观众甲", "在听", now - 3))
    data = ctx.build(now)
    danmaku = [item for item in data["items"] if item["kind"] == "danmaku"]
    check("mic_active 为假", data["mic_active"] is False, str(data["mic_active"]))
    check("弹幕回到 normal", all(item["priority"] == "normal" for item in danmaku), str(danmaku))


def case_model_wins() -> None:
    print("[5] 模型结论优先于规则（两向都要走）")
    now = time.time()
    screen = ("屏幕上是一张菜单，没有战斗画面", now - 3)

    # 5a：话里有「这个」，按规则会带屏幕；模型判 0，就不该带
    fresh_setup(now, screen=screen)
    ctx.feed(line("chat", "观众甲", "这个怎么念", now - 2))
    key = ctx._combo_key(screen[0], "", "这个怎么念")
    ctx._JUDGE[key] = {"screen": False, "desktop": False, "at": now}
    data = ctx.build(now)
    check("模型判 0 时不带屏幕", "screen" not in [i["kind"] for i in data["items"]],
          str(data["sources"]))
    check("来源标 model", data["sources"].get("screen") == "model-no", str(data["sources"]))

    # 5b：话里没有任何关键词，模型判 1，就该带上
    text = "嗯嗯"
    fresh_setup(now, screen=screen)
    ctx.feed(line("chat", "观众甲", text, now - 2))
    key = ctx._combo_key(screen[0], "", text)
    ctx._JUDGE[key] = {"screen": True, "desktop": False, "at": now}
    data = ctx.build(now)
    check("模型判 1 时带屏幕", "screen" in [i["kind"] for i in data["items"]], str(data["sources"]))
    check("来源标 model", data["sources"].get("screen") == "model", str(data["sources"]))


def case_bad_input() -> None:
    print("[6] 坏数据和无关类型不许炸")
    now = time.time()
    fresh_setup(now)
    for raw in ("不是 JSON", "[]", json.dumps({"type": "enter", "nickname": "路人"}),
                json.dumps({"type": "chat", "nickname": "空话", "text": "   "})):
        ctx.feed(raw)
    data = ctx.build(now)
    check("没有条目", data["items"] == [], str(data["items"]))
    check("没有内容时给固定占位（用户要求没开也要带）", "【弹幕】" in data["summary"] and "【屏幕】" in data["summary"] and "【电脑" in data["summary"], data["summary"])


def case_view() -> None:
    print("[7] 两路会话的摘要不一样：观众那路不重复塞弹幕，主播那路带弹幕")
    now = time.time()
    fresh_setup(now)
    ctx.feed(line("chat", "雨曦qwq", "这个怎么打", now - 5))
    ctx.feed(line("mic", "主播", "我先说两句", now - 2))
    live = ctx.build(now, view="live")
    mic = ctx.build(now, view="mic")
    check("观众摘要含弹幕（新契约：弹幕是观众会话的正文）", "雨曦qwq" in live["summary"], live["summary"])
    check("主播摘要含弹幕", "雨曦qwq" in mic["summary"], mic["summary"])
    check("两条会话都不含麦克风块（直连，防自己回自己）", "【麦克风】" not in live["summary"] and "【麦克风】" not in mic["summary"], live["summary"])
    # 2026-11-13 问题 #3：观众那条会话里，这块弹幕就是当前要回的那条。
    # 以前主播一说话就加「（主播在说话，先放一边）」，模型照着去答麦克风那句。
    check("观众摘要不许把当前弹幕标成「先放一边」", "先放一边" not in live["summary"], live["summary"])
    check("主播摘要仍然把弹幕标成背景", "背景" in mic["summary"], mic["summary"])
    check("items 两种都完整", len(live["items"]) == len(mic["items"]),
          f"{len(live['items'])} vs {len(mic['items'])}")


def main() -> int:
    case_dedupe()
    case_all_four()
    case_screen_stale()
    case_mic_priority()
    case_model_wins()
    case_bad_input()
    case_view()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("现场汇总规则测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
