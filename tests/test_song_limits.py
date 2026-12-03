"""点歌限流单测：队列满、同一观众频次、同歌去重三道闸口。

跑法：
    python -X utf8 tests/test_song_limits.py

只调 `lib/song_limits.py` 的纯函数，不连中台、不碰队列、不读写任何文件。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib import song_limits

NOW = 1_000_000.0


def main() -> int:
    failures = []

    def want_reject(reason, song_key, viewer_key, queue_len, guarded, song, now):
        verdict = song_limits.check(song_key, viewer_key, queue_len, guarded, song, now)
        if not verdict or verdict.get("reason") != reason:
            failures.append(f"{song_key}@{viewer_key} 该被 {reason} 拦下，实际 {verdict}")

    def want_pass(song_key, viewer_key, queue_len, guarded, song, now):
        verdict = song_limits.check(song_key, viewer_key, queue_len, guarded, song, now)
        if verdict is not None:
            failures.append(f"{song_key}@{viewer_key} 该放行，实际 {verdict}")

    # 1. 队列满：待播到 QUEUE_LIMIT 首就不收，差一首仍然放
    song_limits.reset()
    want_reject("queue-full", "qingtian", "a1", song_limits.QUEUE_LIMIT, True, "晴天", NOW)
    want_pass("qingtian", "a1", song_limits.QUEUE_LIMIT - 1, True, "晴天", NOW)
    queue_note = song_limits.check("x", "a1", song_limits.QUEUE_LIMIT, True, "X", NOW)
    if queue_note and str(song_limits.QUEUE_LIMIT) not in str(queue_note.get("note") or ""):
        failures.append(f"队列满提示里该有 {song_limits.QUEUE_LIMIT}：{queue_note}")

    # 2. 同一观众：2026-11-15 放宽到 VIEWER_LIMIT（20）首/10 分钟，点满才拦
    song_limits.reset()
    for index in range(song_limits.VIEWER_LIMIT):
        want_pass(f"s{index}", "v1", 0, True, f"S{index}", NOW + index)
        song_limits.remember(f"s{index}", "v1", now=NOW + index)
    want_reject("viewer-limit", "c-extra", "v1", 2, True, "C", NOW + 120)
    want_pass("c-later", "v1", 2, True, "C", NOW + song_limits.VIEWER_WINDOW + 200)
    # 别的观众不受影响
    want_pass("c", "v2", 2, True, "C", NOW + 120)

    # 3. 同一首歌 30 秒内不重复排；过了窗口放行；ok=True 表示「不用再点」不算报错
    song_limits.reset()
    song_limits.remember("qingtian", "v1", now=NOW)
    verdict = song_limits.check("qingtian", "v2", 0, True, "晴天", NOW + 10)
    if not (verdict and verdict.get("ok") is True and verdict.get("duplicate") is True):
        failures.append(f"同歌 10 秒内该返回 duplicate，实际 {verdict}")
    elif verdict.get("reason") != "just-requested":
        failures.append(f"同歌去重 reason 该是 just-requested，实际 {verdict}")
    want_pass("qingtian", "v2", 0, True, "晴天", NOW + song_limits.DUPLICATE_WINDOW + 1)

    # 4. 主播自己 / 控制台 / 背景歌单不套闸口
    song_limits.reset()
    want_pass("x", "主播", song_limits.QUEUE_LIMIT + 5, False, "X", NOW)
    cases = {("douyin", "观众甲"): True, ("douyin", "主播"): False,
             ("console", "主播"): False, ("ambient", "背景歌单"): False,
             ("script", "脚本"): False, ("gift", "大哥"): False,
             ("replay", "回放"): False}
    for (source, user), expect in cases.items():
        got = song_limits.is_viewer(source, user)
        if got is not expect:
            failures.append(f"is_viewer({source},{user}) 应为 {expect}，实际 {got}")
    # 主播自己点过的歌不进观众窗口
    song_limits.remember("x", "主播", now=NOW)
    want_pass("y", "观众甲", 0, True, "Y", NOW)

    # 5. 被拒绝的请求不占名额
    song_limits.reset()
    for _ in range(5):
        want_reject("queue-full", "a", "v1", song_limits.QUEUE_LIMIT, True, "A", NOW)
    want_pass("a", "v1", 0, True, "A", NOW)
    song_limits.remember("a", "v1", now=NOW)
    want_pass("b", "v1", 0, True, "B", NOW)

    # 6. 旧记录会滑出窗口，不会一直长
    song_limits.reset()
    song_limits.remember("old", "v1", now=NOW)
    song_limits.remember("new", "v1", now=NOW + song_limits.VIEWER_WINDOW + 5)
    song_limits.remember("new2", "v2", now=NOW + song_limits.VIEWER_WINDOW + 6)
    want_pass("c", "v1", 0, True, "C", NOW + song_limits.VIEWER_WINDOW + 7)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("点歌限流测试通过：队列满 / 观众频次 / 同歌去重 / 主播豁免 / 拒绝不占名额")
    return 0


if __name__ == "__main__":
    sys.exit(main())
