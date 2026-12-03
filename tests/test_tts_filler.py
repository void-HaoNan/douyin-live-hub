"""句首叹词剥离的回归测试。

2026-11-14 实测：同一句「唔，小穗来啦，自己找地儿坐。」连续 4 次都是 7.64 秒，
去掉开头的「唔」后 2.32–3.36 秒。GPT-SoVITS 会把句首单字叹词拉成很长一个音，
听感是「怪叫 / 拖很长」，而且确定性复现，重试没用。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import tts_text

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}：{detail}" if detail else name)


def main() -> int:
    cases = {
        "唔，小穗来啦，自己找地儿坐。": "小穗来啦，自己找地儿坐。",
        "嗯，鱼眠夏海，头回见你诶。": "鱼眠夏海，头回见你诶。",
        "哎，X_h头一回冒头呀。": "X_h头一回冒头呀。",
        "诶，来了啊": "来了啊",
        "唔、这个": "这个",
        "唔 这个": "这个",
    }
    for src, want in cases.items():
        got = tts_text.strip_leading_filler(src)
        check(f"剥离 {src!r}", got == want, f"得到 {got!r}")

    # 句子中间的叹词不动
    check("句中叹词保留", tts_text.strip_leading_filler("就是唔，这样") == "就是唔，这样")
    check("正常句子不动", tts_text.strip_leading_filler("今天挺好") == "今天挺好")

    # clean() 里真的用上了：清洗后不应该再以「唔，」开头
    spoken, _ = tts_text.clean("唔，小穗来啦，自己找地儿坐。")
    check("clean 之后句首没有叹词", not spoken.startswith("唔"), spoken)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("句首叹词剥离：6 种写法都能剥、句中不动、clean 已接入")
    return 0


if __name__ == "__main__":
    sys.exit(main())
