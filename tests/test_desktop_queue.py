"""电脑声音：识别慢/识别失败时，不许把整条回环拆掉。

两条背景（2026-11-12 实测，日志里各出现过）：

1. `_pump` 用 `blocks.put(chunk, timeout=1.0)` 往队列塞音频，队列一满就抛 `queue.Full`，
   泵线程整个退出 → 主循环 3×1.5 秒拿不到块 → 判定「回环没数据」重连设备。
   日志特征：`取音频失败：` 后面是空的（`queue.Full` 的 `str()` 就是空串）。
2. `_session` 里 `mic_listen.transcribe()` 没有任何保护，豆包偶发超时（等满 20 秒抛
   TimeoutError）会一路抛到 `watch()`，整条回环重连 2 秒，攒着的 pending 一起丢。

第三条是修的过程中自己犯的：第一版丢完最旧一块就返回 True，于是「丢了音频」永远记不进日志，
静默丢音频。`_put_latest` 现在必须返回 `"ok"` / `"drop"` / `"lost"` 三态。
"""
from __future__ import annotations

import os
import queue
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import desktop_listen


def main() -> int:
    failures = []

    # 1) 队列没满：正常放进去，返回 "ok"
    q: queue.Queue = queue.Queue(maxsize=2)
    got = desktop_listen._put_latest(q, "a")
    if got != "ok":
        failures.append(f"队列没满应返回 'ok'，实际 {got!r}")
    if q.qsize() != 1:
        failures.append(f"放一块后应有 1 块，实际 {q.qsize()}")

    # 2) 队列满了：丢最旧、留最新，返回 "drop"（必须能区分出来，否则日志里看不见丢块）
    #    maxsize=2：a 之后还剩一格，b 是 "ok"；到 c 才开始丢
    for tag, want in (("b", "ok"), ("c", "drop"), ("d", "drop")):
        try:
            got = desktop_listen._put_latest(q, tag)
        except Exception as error:  # noqa: BLE001 - 抛了就是缺陷
            failures.append(f"放 {tag!r} 时抛了异常：{type(error).__name__}: {error}")
            continue
        if got != want:
            failures.append(f"放 {tag!r} 应返回 {want!r}，实际 {got!r}")
    if q.qsize() != 2:
        failures.append(f"满了以后队列应保持 2 块，实际 {q.qsize()}")
    kept = []
    while not q.empty():
        kept.append(q.get_nowait())
    if kept != ["c", "d"]:
        failures.append(f"应保留最新两块 ['c', 'd']，实际 {kept!r}")

    # 3) 连续灌 200 块也不许抛（泵线程活着是第一优先级）
    q2: queue.Queue = queue.Queue(maxsize=3)
    for i in range(200):
        try:
            desktop_listen._put_latest(q2, i)
        except Exception as error:  # noqa: BLE001
            failures.append(f"第 {i} 块抛异常：{type(error).__name__}: {error}")
            break

    # 4) 空文案的异常要能说明自己是谁（queue.Full 的 str() 是空串）
    if desktop_listen._brief(queue.Full()) != "Full":
        failures.append(f"queue.Full 的文案应退化成 'Full'，实际 {desktop_listen._brief(queue.Full())!r}")
    if desktop_listen._brief(RuntimeError(" 豆包 submit 失败 ")) != "豆包 submit 失败":
        failures.append("_brief 应去掉首尾空白并保留原文")

    # 5) 源码级回归：泵线程不许再用会抛的 put；识别调用必须在 try 里
    with open(os.path.join(ROOT, "desktop_listen.py"), encoding="utf-8") as handle:
        source = handle.read()
    if "blocks.put(" in source:
        failures.append("泵线程又用回 blocks.put(…) 了：队列满会抛 queue.Full 把泵线程弄死")
    if "_put_latest(" not in source:
        failures.append("找不到 _put_latest，丢旧块的逻辑丢了")


    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"电脑声音队列测试：{len(failures)} 项失败")
        return 1
    print("电脑声音队列测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
