"""语音合成入口的文本过滤：念不出的字不能送到 9880。

2026-11-12 真打 9880 的实测（25 个样本，命令留在 docs/语音合成哑火-文本过滤与超时-20261112.md）：
- 含假名（ヨルシカ / さん / か）、韩文（ㅍ_ㅍ）、藏文标记（༺❄༻）、组合符（ʜᴀᴘᴘʏ̆̈）
  一律在 200 之后掐断连接；
- 单个 ❄ ✨ ♡ ✦ ～ < >、英文名字、普通中文都正常。
所以这里只保证三件事：日文整句跳过、别的念不出的字按字剔除、全剔空就交回空串（调用方回 400）。
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import tts_text

CASES = [
    # (输入, 期望送进 9880 的文本)
    ("测试一下，一二三。", "测试一下，一二三。"),
    ("那唱这首，秒針を噛む。", "那唱这首"),
    ("唔，༺❄༻ 来啦，刚进门那位，这边坐呗。", "来啦，刚进门那位，这边坐呗。"),
    ("唔，✨来啦。", "来啦。"),
    ("唔，Natsuさん头回来啊，进来坐坐嘛。", "进来坐坐嘛。"),
    ("一千个ㅍ_ㅍ，头回来啊，坐吧。", "一千个，头回来啊，坐吧。"),
    ("ʜᴀᴘᴘʏ̆̈", ""),
    ("😀😀😀", ""),
    ("。。。", ""),
    ("   ", ""),
    ("", ""),
]

DROPPED_CASES = [
    ("那唱这首，秒針を噛む。", "秒針を噛む"),
    ("😀😀😀", "😀😀😀"),
]

CUT_ERRORS = [
    ("Response payload is not completed: <TransferEncodingError: 400, message=" +
     "'Not enough data to satisfy transfer length header.'>", True),
    ("Cannot connect to host 127.0.0.1:9880 ssl:default [远程计算机拒绝网络连接。]", False),
    ("9880 返回 400: tts failed", False),
]
class FakePayloadError(Exception):
    """名字和 aiohttp.ClientPayloadError 一样：真跑的时候抓的就是它。"""


FakePayloadError.__name__ = "ClientPayloadError"


def main() -> int:
    failures = []
    for source, want in CASES:
        got, _note = tts_text.clean(source)
        if got != want:
            failures.append(f"clean({source!r}) = {got!r}，期望 {want!r}")
    for source, want_note in DROPPED_CASES:
        _got, note = tts_text.clean(source)
        if want_note not in note:
            failures.append(f"clean({source!r}) 的跳过说明里没有 {want_note!r}：{note!r}")
    if tts_text.clean("测试一下，一二三。")[1]:
        failures.append("没跳过任何东西时，说明应当是空串")
    # 幂等：过滤过的文本再过滤一次不该变
    for source, _want in CASES:
        once = tts_text.clean(source)[0]
        twice = tts_text.clean(once)[0]
        if once != twice:
            failures.append(f"过滤不幂等：{source!r} → {once!r} → {twice!r}")
    if not tts_text.is_stream_cut(FakePayloadError("x")):
        failures.append("ClientPayloadError 应当判成上游掐断")
    for message, want in CUT_ERRORS:
        if tts_text.is_stream_cut(RuntimeError(message)) != want:
            failures.append(f"is_stream_cut({message[:40]!r}) 判错了，期望 {want}")
    if failures:
        for item in failures:
            print("✗", item)
        return 1
    print(f"文本过滤 {len(CASES)} 个用例通过；跳过说明与掐断判定正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
