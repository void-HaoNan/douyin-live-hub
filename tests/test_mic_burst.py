"""麦克风「说完再回」：合并规则和停顿判定。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live"
sys.path.insert(0, ROOT)
sys.path.insert(0, PLUGIN)

from mic_burst import (
    MIC_MAX_SPAN,
    MIC_SILENCE_GAP,
    decide_flush,
    merge_mic_segments,
)


def main() -> int:
    failures = []

    # 1) 三段拼接成一句，顺序不变
    merged = merge_mic_segments(["喂鱼去了", "呵呵呵呵", "不是这这个人这么忧郁的吗？"])
    if merged != "喂鱼去了，呵呵呵呵，不是这这个人这么忧郁的吗":
        failures.append(f"三段合并结果不对：{merged!r}")

    # 2) 后一段是前一段的延长版：只留长的
    if merge_mic_segments(["我今天", "我今天很累", "我今天很累啊"]) != "我今天很累啊":
        failures.append("前缀重复没合并干净")

    # 3) 完全重复只留一份
    if merge_mic_segments(["a", "a", "b"]) != "a，b":
        failures.append(f"重复段没去掉：{merge_mic_segments(['a', 'a', 'b'])!r}")

    # 4) 空段不参与
    if merge_mic_segments(["", "  ", "你好"]) != "你好":
        failures.append("空段没跳过")

    # 5) 停顿判定
    now = 1000.0
    if decide_flush(now, now - 5, now - 0.5) != "wait":
        failures.append("刚说完 0.5 秒就发，太急")
    if decide_flush(now, now - 5, now - MIC_SILENCE_GAP - 0.1) != "quiet":
        failures.append("停顿够了应该发")
    if decide_flush(now, now - MIC_MAX_SPAN - 1, now) != "span":
        failures.append("说太久应该强制发")

    # 6) 阈值合理：停顿比最长跨度短
    if not 0.5 <= MIC_SILENCE_GAP <= 3.0:
        failures.append(f"停顿阈值不现实：{MIC_SILENCE_GAP}")
    if not MIC_SILENCE_GAP < MIC_MAX_SPAN:
        failures.append("最长跨度应该大于停顿阈值")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 麦克风合并：三段并一句、去重去前缀、停顿/超长才发")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
