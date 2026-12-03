"""短句合成失败必须真的回退流式，健康状态必须跟随真实结果。"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import hub_handlers_controls as handlers

PCM = b"\x00\x00" * 32000


class FakeRequest:
    def __init__(self):
        self.query = {}

    async def json(self, loads=json.loads):
        return {"text": "短句自检"}


class FakeResponse:
    def __init__(self, write_error=None):
        self.write_error = write_error
        self.chunks = []

    async def prepare(self, _request):
        return None

    async def write(self, data):
        if self.write_error is not None:
            raise self.write_error
        self.chunks.append(data)

    async def write_eof(self):
        return None


class FakeUpstream:
    status = 200

    def __init__(self):
        self.content = self

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    async def iter_chunked(self, _size):
        yield PCM


class FakeSession:
    posts = 0

    def __init__(self, *_args, **_kwargs):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_args):
        return False

    def post(self, *_args, **_kwargs):
        type(self).posts += 1
        return FakeUpstream()


def run_flow(short_error=None, write_error=None):
    response = FakeResponse(write_error)
    original = (handlers._tts_bytes, handlers.web.StreamResponse, handlers.ClientSession,
                handlers.tts_params, handlers.queue.voice_level)
    old_error = dict(handlers.LAST_ERROR)
    old_active = dict(handlers.TTS_ACTIVE)
    old_texts = list(handlers.TTS_TEXTS)
    FakeSession.posts = 0

    async def fake_short(_body, timeout=60.0):
        if short_error is not None:
            raise short_error
        return PCM

    try:
        handlers._tts_bytes = fake_short
        handlers.web.StreamResponse = lambda **_kwargs: response
        handlers.ClientSession = FakeSession
        handlers.tts_params = lambda: {"param": "value"}
        handlers.queue.voice_level = lambda _value: None
        handlers.LAST_ERROR.update({"text": "旧错误", "at": time.time()})
        handlers.TTS_ACTIVE.update({"count": 0, "at": 0.0})
        asyncio.run(handlers.handle_tts_stream(FakeRequest()))
        return (response.chunks, FakeSession.posts, dict(handlers.LAST_ERROR),
                handlers.TTS_ACTIVE["count"])
    finally:
        (handlers._tts_bytes, handlers.web.StreamResponse, handlers.ClientSession,
         handlers.tts_params, handlers.queue.voice_level) = original
        handlers.LAST_ERROR.clear()
        handlers.LAST_ERROR.update(old_error)
        handlers.TTS_ACTIVE.clear()
        handlers.TTS_ACTIVE.update(old_active)
        handlers.TTS_TEXTS.clear()
        handlers.TTS_TEXTS.extend(old_texts)


def main() -> int:
    failures = []

    chunks, posts, error, active = run_flow()
    if chunks != [PCM] or posts != 0:
        failures.append("短句成功没有直接返回整段音频")
    if error.get("text"):
        failures.append(f"短句成功仍保留旧健康错误：{error}")
    if active != 0:
        failures.append(f"短句成功未释放在合成计数：{active}")

    chunks, posts, error, active = run_flow(short_error=RuntimeError("整段失败"))
    if chunks != [PCM] or posts != 1:
        failures.append(f"整段失败没有真正回退流式：chunks={len(chunks)} posts={posts}")
    if error.get("text"):
        failures.append(f"流式回退成功仍保留健康错误：{error}")
    if active != 0:
        failures.append(f"回退后在合成计数泄漏：{active}")

    _chunks, posts, error, active = run_flow(
        write_error=RuntimeError("Cannot write to closing transport"))
    if posts != 0:
        failures.append("客户端断开不应该再发起流式请求")
    if error.get("text"):
        failures.append(f"客户端断开被误报为服务故障：{error}")
    if active != 0:
        failures.append(f"客户端断开后在合成计数泄漏：{active}")

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("短句流程测试通过：成功清错 / 上游失败回退 / 客户端断开不误报")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
