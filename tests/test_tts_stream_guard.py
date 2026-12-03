"""语音合成接口的入口守卫：念不出的文本要当场 400，别去打扰 9880。

背景（2026-11-12）：一条带 `༺❄༻` 的回复让 9880 在 200 之后掐断连接，中台只看到
`Response payload is not completed: <TransferEncodingError: 400 ...>`——那个 400 是解析器的
错误码，不是上游状态码，于是日志里写着「流式语音 400」，谁都以为是 9880 或语音识别坏了。

这个测试只验入口这一段（不联网、不占 GPU、不碰真 aiohttp 连接）：
- 空文本 / 全是没有能念的字的文本 → 400，且错误说明能看懂；
- 正常文本不能被过滤挡掉（流响应换成假实现，TTS_API 指到没人监听的端口）。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import hub_handlers_controls as handlers

BAD_TEXTS = [
    ("   ", "text 为空"),
    ("", "text 为空"),
    ("😀😀😀", "没有可朗读"),
    ("。。。", "没有可朗读"),
    ("秒針を噛む", "没有可朗读"),
]


class FakeRequest:
    """只实现 handle_tts_stream 用到的那几个成员。"""

    def __init__(self, payload: dict):
        self._payload = payload
        self.query: dict = {}
        self.method = "POST"
        self.version = (1, 1)
        self.headers: dict = {}
        self.remote = "127.0.0.1"

    async def json(self, loads=json.loads):
        return self._payload


class FakeStreamResponse:
    """替掉 aiohttp 的流响应：prepare 要真 transport，这里不需要。"""

    def __init__(self, headers=None):
        self.headers = headers or {}
        self.status = 200
        self.chunks: list = []

    async def prepare(self, request):
        return None

    async def write(self, chunk):
        self.chunks.append(chunk)

    async def write_eof(self):
        return None


async def ask(text: str) -> tuple:
    response = await handlers.handle_tts_stream(FakeRequest({"text": text}))
    body = {}
    raw = getattr(response, "body", b"") or b""
    if raw:
        try:
            body = json.loads(raw.decode("utf-8", "ignore"))
        except json.JSONDecodeError:
            body = {"raw": raw[:80].decode("utf-8", "ignore")}
    return int(getattr(response, "status", 0)), body


def main() -> int:
    failures = []
    for text, want in BAD_TEXTS:
        status, body = asyncio.run(ask(text))
        if status != 400:
            failures.append(f"{text!r} 应当 400，实际 {status} {body}")
            continue
        if want not in str(body.get("error") or ""):
            failures.append(f"{text!r} 的错误说明里没有「{want}」：{body}")
    # 正常文本必须过筛：流响应换假实现、9880 指到没人监听的端口，
    # 只要不是 400 就说明它真的往下走了（503 = 本机没配 TTS 参数，也算过筛）。
    real_api, real_stream = handlers.TTS_API, handlers.web.StreamResponse
    handlers.TTS_API = "http://127.0.0.1:1/tts"
    handlers.web.StreamResponse = FakeStreamResponse
    try:
        status, body = asyncio.run(ask("测试一下，一二三。"))
    finally:
        handlers.TTS_API, handlers.web.StreamResponse = real_api, real_stream
    if status == 400:
        failures.append(f"正常文本被当成念不出：{body}")
    if failures:
        for item in failures:
            print("✗", item)
        return 1
    print(f"入口守卫 {len(BAD_TEXTS)} 个拒绝用例 + 1 个放行用例通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
