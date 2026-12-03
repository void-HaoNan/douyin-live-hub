"""短句时长守门的判据测试。

2026-11-14 实测：同一句「哟，米塔，又来了啊」8 次里 1 次 4.74 秒、1 次 3.10 秒，
其余 2.54 秒。欢迎/关注/礼物正好是这个长度，主播听到的就是「怪叫、拖很长」。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from hub_handlers_controls import short_line_abnormal

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}：{detail}" if detail else name)


def main() -> int:
    # 9 字 ≈ 1.8 秒（按 5 字/秒）
    check("正常短句不判异常", not short_line_abnormal(1.9, 9), "1.9s / 9 字")
    check("2.54 秒也不判异常", not short_line_abnormal(2.54, 9), "2.54s / 9 字")
    check("3.80 秒在容差内", not short_line_abnormal(3.80, 11), "3.80s / 11 字")
    check("4.74 秒判拖长", short_line_abnormal(4.74, 9), "4.74s / 9 字")
    check("4.20 秒判拖长", short_line_abnormal(4.20, 9), "4.20s / 9 字")
    check("过短（0.2 秒）判异常", short_line_abnormal(0.2, 9), "0.2s / 9 字")
    check("空文本不误判", not short_line_abnormal(1.0, 0))
    check("零时长不误判", not short_line_abnormal(0.0, 9))
    # 长句按同样比例算：20 字 ≈ 4 秒，8 秒才判拖长
    check("长句 5 秒不算拖长", not short_line_abnormal(5.0, 20), "5s / 20 字")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("短句时长守门：拖长/过短能判别，正常与空输入不误判")
    return 0


if __name__ == "__main__":
    sys.exit(main())
