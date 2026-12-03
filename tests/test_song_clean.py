"""歌名清洗回归：削两侧填充，但绝不削坏真歌名。

2026-11-14 实测的脏名：「一下晴天」「起风了 谢谢」「Let Me Go》嘛」；
同时也踩到了反向的坑：第一版规则把《你的酒馆对我打了烊》削成《酒馆对我打了烊》。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import song_intent

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}：{detail}" if detail else name)


def main() -> int:
    dirty = {
        "一下晴天": "晴天",
        "起风了 谢谢": "起风了",
        "Let Me Go》嘛": "Let Me Go",
        "帮我 孤勇者 呗": "孤勇者",
        "麻烦你一下 晴天": "晴天",
    }
    for src, want in dirty.items():
        got = song_intent.clean_song_name(src)
        check(f"清洗 {src!r}", got == want, f"得到 {got!r}")

    # 量词开头：削掉后还得像歌名才削（2026-11-14 补测发现的漏判）
    for src, want in (("个 晴天", "晴天"), ("首晴天", "晴天"), ("一首 晴天", "晴天")):
        got = song_intent.clean_song_name(src)
        check(f"量词 {src!r}", got == want, f"得到 {got!r}")

    # 反向：真歌名不能被削
    keep = ("你的酒馆对我打了烊", "一个人", "再见", "晴天", "算了", "诺言")
    for name in keep:
        got = song_intent.clean_song_name(name)
        check(f"保留真歌名 {name!r}", got == name, f"被削成 {got!r}")

    # 网关这一层
    verdict = song_intent.decide("大肥鱼唱一下晴天", "douyin", "")
    check("网关认出 cover", verdict["action"] == "cover", verdict["action"])
    check("网关歌名干净", verdict["song"] == "晴天", verdict["song"])
    verdict = song_intent.decide("给我唱个 晴天", "douyin", "")
    check("「给我唱个 晴天」判成唱歌", verdict["action"] == "cover", verdict["action"])
    check("量词被削掉", verdict["song"] == "晴天", verdict["song"])

    verdict = song_intent.decide("来一首 起风了 谢谢", "douyin", "")
    check("后置语气被削掉", verdict["song"] == "起风了", verdict["song"])

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("歌名清洗：脏名能削干净、真歌名不被削、网关取到干净歌名")
    return 0


if __name__ == "__main__":
    sys.exit(main())
