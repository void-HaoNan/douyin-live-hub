"""歌词时间戳解析：1/2/3 位小数都按十进制解释，且所有取词路径共用一份实现。

只 mock urllib，不访问 3003，也不写 data/covers。
"""
from __future__ import annotations

import json
import os
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import media_watch

LRC = "[00:12.5]一位\n[00:12.34]两位\n[00:12.345]三位\n[01:02.5]四分"
TLRC = "[00:12.5]one\n[00:12.34]two\n[00:12.345]three"
WANT = [12.5, 12.34, 12.345, 62.5]


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def read(self):
        return self.payload


def fake_urlopen(url, timeout=0):
    if "/search?" in url:
        return Response(json.dumps({
            "result": {"songs": [{"id": 42, "al": {"picUrl": ""}}]}
        }).encode())
    if "/song/detail" in url:
        return Response(json.dumps({"songs": [{"al": {"picUrl": ""}}]}).encode())
    if "/lyric?" in url:
        return Response(json.dumps({"lrc": {"lyric": LRC},
                                    "tlyric": {"lyric": TLRC}}).encode())
    raise AssertionError(url)


def stamps(lines):
    return [round(float(item[0]), 6) for item in lines]


def main() -> int:
    failures = []

    parsed = media_watch._parse_lyric_lines(LRC)
    got = stamps(parsed)
    if len(got) != len(WANT) or any(abs(a - b) > 1e-9 for a, b in zip(got, WANT)):
        failures.append(f"解析器小数位解释不对：{got}（应为 {WANT}）")

    calls = []
    original = media_watch._parse_lyric_lines

    def spy(text):
        calls.append(text)
        return original(text)

    with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen), \
            mock.patch("media_watch._parse_lyric_lines", side_effect=spy):
        result = media_watch._art_and_lyrics("同名")

    got = stamps(result.get("lines") or [])
    if len(got) != len(WANT) or any(abs(a - b) > 1e-9 for a, b in zip(got, WANT)):
        failures.append(f"_art_and_lyrics 原文时间戳与解析器不一致：{got}（应为 {WANT}）")
    got_trans = stamps(result.get("trans") or [])
    want_trans = [12.5, 12.34, 12.345]
    if (len(got_trans) != len(want_trans)
            or any(abs(a - b) > 1e-9 for a, b in zip(got_trans, want_trans))):
        failures.append(f"_art_and_lyrics 译文时间戳与解析器不一致：{got_trans}")
    if len(calls) < 2:
        failures.append(f"_art_and_lyrics 没有共用 _parse_lyric_lines：只调了 {len(calls)} 次")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("歌词解析测试通过：1/2/3 位小数统一按十进制解析，原文和译文共用同一实现")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
