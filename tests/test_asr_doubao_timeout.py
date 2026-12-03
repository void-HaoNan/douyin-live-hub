"""豆包整段识别的超时口径：到点就认输，而且要说清死在哪一步。

背景（2026-11-12 实测）：3063 次成功里中位 966ms、P99 2153ms；原来 `DOUBAO_WAIT=20`，
上游不吐字时要干等 20 秒，`mic_listen` 再等 20 秒 → 一句话卡 40 秒，麦克风主循环跟着停。
现在 6 秒、HTTP 单次 8 秒，超时消息里带音频时长、submit 状态、最后一次 query 状态和 request_id，
下次对豆包侧日志才有东西可对。

这里不联网：把 `urllib.request.urlopen` 换成假响应，submit 成功、query 一直「处理中」，
看它会不会在 DOUBAO_WAIT 之内抛 TimeoutError，以及消息里有没有这几样。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import asr_upload

CONN = {"key": "fake-key", "resource": "volc.seedasr.auc", "id": "doubao_asr"}


class FakeResponse:
    def __init__(self, code: str, body: bytes = b"{}"):
        self.headers = {"X-Api-Status-Code": code}
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


calls = {"submit": 0, "query": 0}


def fake_urlopen(request, timeout=None):
    url = getattr(request, "full_url", "")
    if url.endswith("/submit"):
        calls["submit"] += 1
        return FakeResponse("20000000")
    calls["query"] += 1
    return FakeResponse("20000001")


def main() -> int:
    failures = []
    if asr_upload.DOUBAO_WAIT > 8:
        failures.append(f"DOUBAO_WAIT 还是 {asr_upload.DOUBAO_WAIT} 秒，正常最长才 2.5 秒")
    import urllib.request
    real_open = urllib.request.urlopen
    real_wait, real_poll = asr_upload.DOUBAO_WAIT, asr_upload.DOUBAO_POLL
    urllib.request.urlopen = fake_urlopen
    asr_upload.DOUBAO_WAIT, asr_upload.DOUBAO_POLL = 0.3, 0.05
    wav = asr_upload._wav_bytes([0.0] * 32000)  # 2 秒 16k 单声道
    started = time.perf_counter()
    try:
        asr_upload._recognize_doubao(CONN, wav)
        failures.append("该超时却返回了结果")
    except TimeoutError as error:
        message = str(error)
        elapsed = time.perf_counter() - started
        for want in ("音频 2.0s", "submit 20000000", "最后 query 20000001", "req "):
            if want not in message:
                failures.append(f"超时消息里少了「{want}」：{message}")
        if elapsed > 2.0:
            failures.append(f"等了 {elapsed:.1f} 秒才认输，超时口径没生效")
        if calls["submit"] != 1:
            failures.append(f"submit 调了 {calls['submit']} 次，应当 1 次")
        if calls["query"] < 2:
            failures.append(f"query 只调了 {calls['query']} 次，轮询没跑起来")
    finally:
        urllib.request.urlopen = real_open
        asr_upload.DOUBAO_WAIT, asr_upload.DOUBAO_POLL = real_wait, real_poll
    if failures:
        for item in failures:
            print("✗", item)
        return 1
    print("豆包超时：按 6 秒口径认输，消息里带音频时长/状态码/request_id")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
