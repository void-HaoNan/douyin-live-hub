"""翻唱失败冷却的回归测试：同一首刚失败过，不许马上重排预处理。

2026-11-08 现场：RVC 掉线时有人反复点同一首，submit 每次都清掉失败标记，
于是每轮都重跑一次注定失败的预处理（顺带把 TTS 杀了）。这里钉住冷却判断。
"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc as svc

SONGS = ["冷却测试-没失败", "冷却测试-刚失败", "冷却测试-过期"]


def main() -> int:
    failures = []
    for song in SONGS:
        svc._prepare_failed.pop(song, None)

    # 1) 没失败过：允许
    if not svc.cover_retry_allowed(SONGS[0]):
        failures.append("没失败过的歌应该允许排预处理")

    # 2) 刚刚失败：不许
    svc._prepare_failed[SONGS[1]] = time.time()
    if svc.cover_retry_allowed(SONGS[1]):
        failures.append("刚失败过的歌不该立刻重排预处理")

    # 3) 超过冷却期：允许
    svc._prepare_failed[SONGS[2]] = time.time() - svc.COVER_FAIL_COOLDOWN - 1
    if not svc.cover_retry_allowed(SONGS[2]):
        failures.append("超过冷却期应该允许重试")

    # 4) 冷却期是 10 分钟
    if svc.COVER_FAIL_COOLDOWN != 600:
        failures.append(f"冷却期应为 600 秒，实际 {svc.COVER_FAIL_COOLDOWN}")

    # 5) 冷却期内失败时间不会被误读成 0（0 会被当「没失败」放行）
    fresh = time.time() - 5
    svc._prepare_failed[SONGS[1]] = fresh
    if svc.cover_retry_allowed(SONGS[1]):
        failures.append("冷却期内的失败被当成没失败")

    for song in SONGS:
        svc._prepare_failed.pop(song, None)

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"翻唱冷却测试：{len(failures)} 项失败")
        return 1
    print("翻唱冷却测试：5 项全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
