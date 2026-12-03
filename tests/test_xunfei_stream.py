"""讯飞持续流式与整段兜底协议测试（完全离线，不联网、不读真实密钥）。

覆盖两套协议：
- RTASR LLM 持续流式：wss://office-api-ast-dx.iflyaisol.com/ast/communicate/v1
  独立 HMAC-SHA1 签名、16k PCM / 1280 字节 / 40ms、中间结果、type=0 终句、
  error、ls，以及只在关流时发送 end + 同一个 sessionId；
- 经典 IAT 整段兜底：ws-api.xfyun.cn/v2/iat，官方 eos（默认 2000ms）、
  40ms 分帧、status 0/1/2 正确收尾。

假 WebSocket 只验证协议和会话行为；真实账号验收不在这里做。

跑法：
    python -X utf8 tests/test_xunfei_stream.py
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
import threading
import time
import types
import urllib.parse
from datetime import UTC, datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import aiohttp

APP_ID = "xf-app-fixed"
API_KEY = "xf-key-fixed"
API_SECRET = "xf-secret-fixed"
SESSION_ID = "session-fixed-0001"
UTC_TEXT = "2026-11-17T12:00:00+0800"
STARTED = {"action": "started", "code": "0"}
#: 真实云端握手帧：外层没有 action，started 在 data 里，msg_type=action
REAL_STARTED = {
    "data": {
        "action": "started",
        "contextId": "ctx@real-test",
        "extra_func": {},
        "sessionId": "session-from-server",
    },
    "msg_type": "action",
}

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def wait_for(predicate, timeout: float = 3.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.01)
    return bool(predicate())


def _query(url: str) -> dict:
    return {key: values[0] for key, values in
            urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}


def _rtasr_pcm() -> bytes:
    return bytes((index * 7) % 256 for index in range(6400))


def _st(text: str, result_type: str) -> dict:
    return {"cn": {"st": {
        "type": result_type,
        "rt": [{"ws": [{"cw": [{"w": text[:2]}, {"w": text[2:]}]}]}],
    }}}


def _classic_result(text: str, status: int) -> dict:
    return {"code": 0, "data": {"status": status, "result": {
        "ws": [{"cw": [{"w": text}]}],
    }}}


def case_rtasr_url() -> None:
    print("[1] RTASR LLM 地址与独立 HMAC-SHA1 签名")
    import asr_xunfei_stream as xf

    url = xf.build_rtasr_url(APP_ID, API_KEY, API_SECRET,
                             session_id=SESSION_ID, utc=UTC_TEXT)
    parsed = urllib.parse.urlparse(url)
    query = _query(url)
    check("地址对", (parsed.scheme, parsed.netloc, parsed.path)
          == ("wss", "office-api-ast-dx.iflyaisol.com", "/ast/communicate/v1"),
          url[:80])
    check("参数齐全", all(query.get(key) for key in
                        ("accessKeyId", "appId", "uuid", "utc", "audio_encode",
                         "lang", "samplerate", "signature")), str(sorted(query)))
    check("16k PCM 参数", query.get("audio_encode") == "pcm_s16le"
          and query.get("samplerate") == "16000", str(query))
    check("sessionId 进了 uuid", query.get("uuid") == SESSION_ID, query.get("uuid"))

    unsigned = {key: value for key, value in query.items() if key != "signature"}
    origin = "&".join(
        f"{urllib.parse.quote(str(key))}={urllib.parse.quote(str(value))}"
        for key, value in sorted(unsigned.items()))
    expected = base64.b64encode(
        hmac.new(API_SECRET.encode(), origin.encode(), hashlib.sha1).digest()
    ).decode()
    check("签名可独立复算", query.get("signature") == expected,
          f"{query.get('signature')} vs {expected}")
    other = xf.build_rtasr_url(APP_ID, API_KEY, "另一个密钥",
                               session_id=SESSION_ID, utc=UTC_TEXT)
    check("换密钥签名要变",
          _query(other).get("signature") != query.get("signature"),
          "签名没变，可能是写死的")
    check("错误文字脱敏", xf.redact(
        f"bad {API_KEY} {API_SECRET} wss://host/ast?accessKeyId={API_KEY}&signature=SIG",
        API_KEY, API_SECRET).find(API_KEY) == -1, xf.redact(
            f"bad {API_KEY} {API_SECRET} wss://host/ast?accessKeyId={API_KEY}&signature=SIG",
            API_KEY, API_SECRET))


def case_rtasr_parse() -> None:
    print("[2] RTASR LLM 中间结果 / type=0 终句 / error / ls")
    import asr_xunfei_stream as xf

    partial = xf.parse_rtasr_message(
        {"data": {"seg_id": 3, **_st("今天天气", "1")}})
    check("type=1 是中间结果", partial.kind == "partial"
          and partial.text == "今天天气" and partial.seg_id == 3,
          str(partial))
    final = xf.parse_rtasr_message(
        {"data": {"seg_id": 3, "ls": True, **_st("今天天气不错。", "0")}})
    check("type=0 是终句", final.kind == "final"
          and final.text == "今天天气不错。", str(final))
    check("ls 被带出来", final.ls is True, str(final))
    missing_type = xf.parse_rtasr_message({"data": {"seg_id": 1, **_st("兜底", "")}})
    check("缺 type 时按终句兜底", missing_type.kind == "final"
          and missing_type.text == "兜底", str(missing_type))
    coded = xf.parse_rtasr_message(
        {"code": "200", "data": {"seg_id": 1, **_st("有效", "0")}})
    check("成功帧带 code 不算错误", coded.kind == "final" and coded.text == "有效",
          str(coded))
    ack = xf.parse_rtasr_message({"action": "started", "code": "200"})
    check("启动 ack 不算错误", ack.kind != "error", str(ack))
    check("启动 action 不误判终句", ack.kind not in ("final", "partial")
          and ack.action == "started", str(ack))
    data_string = xf.parse_rtasr_message({
        "action": "result",
        "data": json.dumps({"seg_id": 2, **_st("字符串数据", "0")},
                           ensure_ascii=False),
    })
    check("data 是 JSON 字符串也能解析", data_string.kind == "final"
          and data_string.text == "字符串数据", str(data_string))

    real = xf.parse_rtasr_message(REAL_STARTED)
    check("真实 started 帧识别 data.action", real.action == "started", str(real))
    check("真实 started 不误判终句", real.kind not in ("final", "partial"),
          str(real))
    check("真实 started 不产生用户文本", real.text == ""
          and "ctx@real-test" not in real.text
          and "session-from-server" not in real.text, str(real))

    class Msg:
        type = aiohttp.WSMsgType.TEXT

        def __init__(self, payload) -> None:
            self.data = json.dumps(payload, ensure_ascii=False)

    started_finals: list[str] = []
    started_handler = xf.XunfeiRtasrStream(
        APP_ID, API_KEY, API_SECRET, on_final=started_finals.append,
        log=lambda _m: None)
    check("真实 started 不结束接收/不回调终句",
          asyncio.run(started_handler._handle(Msg(REAL_STARTED))) is False
          and started_finals == [], str(started_finals))

    real_string = dict(REAL_STARTED)
    real_string["data"] = json.dumps(REAL_STARTED["data"], ensure_ascii=False)
    string_started = xf.parse_rtasr_message(real_string)
    check("data 字符串里的 started", string_started.action == "started"
          and string_started.kind not in ("final", "partial")
          and string_started.text == "", str(string_started))

    outer_result = {
        "action": "result",
        "msg_type": "action",
        "data": {"action": "started", "seg_id": 1, **_st("外层结果", "0")},
    }
    outer = xf.parse_rtasr_message(outer_result)
    check("外层 action=result 优先", outer.action == "result"
          and outer.kind == "final" and outer.text == "外层结果", str(outer))

    leaky = (f"bad key {API_KEY} url wss://host/ast?accessKeyId={API_KEY}"
             f"&signature=SIG")
    error = xf.parse_rtasr_message(
        {"action": "error", "code": "35001", "desc": leaky},
        secrets=(API_KEY, API_SECRET))
    check("error 带错误码", error.kind == "error" and "35001" in error.error,
          str(error))
    check("error 不带密钥/签名 URL", API_KEY not in error.error
          and API_SECRET not in error.error and "signature=SIG" not in error.error
          and "wss://" not in error.error, error.error)

    frc = xf.parse_rtasr_message({"res_type": "frc", "data": {"desc": "功能异常"}},
                                 secrets=(API_KEY,))
    check("frc 功能异常", frc.kind == "error" and "功能异常" in frc.error, str(frc))
    frc_bad = xf.parse_rtasr_message({"res_type": "frc", "data": "oops"},
                                     secrets=(API_KEY,))
    check("frc 非对象也要报错", frc_bad.kind == "error" and bool(frc_bad.error),
          str(frc_bad))
    bad = xf.parse_rtasr_message("不是字典", secrets=(API_KEY,))
    check("非对象要报错", bad.kind == "error" and bad.error, str(bad))

    class Msg:
        type = aiohttp.WSMsgType.TEXT

        def __init__(self, payload) -> None:
            self.data = json.dumps(payload, ensure_ascii=False)

    errors: list[str] = []
    handler = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                   on_error=errors.append, log=lambda _m: None,
                                   tag="测试")
    check("普通终句不结束接收",
          asyncio.run(handler._handle(Msg(
              {"data": {"seg_id": 1, **_st("普通", "0")}}))) is False)
    check("中间结果不结束接收",
          asyncio.run(handler._handle(Msg(
              {"data": {"seg_id": 1, **_st("中间", "1")}}))) is False)
    check("ls 结束接收",
          asyncio.run(handler._handle(Msg(
              {"data": {"seg_id": 1, "ls": True, **_st("结束", "0")}}))) is True)
    check("错误结束接收",
          asyncio.run(handler._handle(Msg(
              {"action": "error", "code": "35001", "desc": "bad"}))) is True)
    check("接收循环错误已回调", bool(errors), str(errors))


def case_frames() -> None:
    print("[3] 16k PCM / 1280 字节 / 40ms 切片与节奏")
    import asr_xunfei_stream as xf

    check("常量对", xf.SAMPLE_RATE == 16000 and xf.FRAME_BYTES == 1280
          and xf.FRAME_MS == 40 and abs(xf.FRAME_SECONDS - 0.04) < 1e-9,
          f"{xf.SAMPLE_RATE} {xf.FRAME_BYTES} {xf.FRAME_MS} {xf.FRAME_SECONDS}")
    pcm = _rtasr_pcm()[:3000]
    frames = list(xf.pcm_frames(pcm))
    check("切片大小", [len(one) for one in frames] == [1280, 1280, 440],
          str([len(one) for one in frames]))
    check("拼回原文", b"".join(frames) == pcm, "切片内容不一致")

    class FakeWS:
        def __init__(self) -> None:
            self.sent: list[bytes] = []
            self.texts: list[str] = []

        async def send_bytes(self, data: bytes) -> None:
            self.sent.append(data)

        async def send_str(self, data: str) -> None:
            self.texts.append(data)

    session = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET, session_id=SESSION_ID)
    paced: list[float] = []

    async def fake_pace() -> None:
        paced.append(session.frame_seconds)

    session._pace = fake_pace
    ws = FakeWS()
    asyncio.run(session._send_audio(ws, pcm))
    check("跨 feed 只发整帧", [len(one) for one in ws.sent] == [1280, 1280],
          str([len(one) for one in ws.sent]))
    check("余数留在缓冲", len(session._pending) == 440, str(len(session._pending)))
    check("每帧后都等待（含末帧）", paced == [0.04, 0.04], str(paced))
    asyncio.run(session._send_eos(ws))
    check("关流先冲余数", [len(one) for one in ws.sent] == [1280, 1280, 440],
          str([len(one) for one in ws.sent]))
    check("余数帧后也等待", paced == [0.04, 0.04, 0.04], str(paced))
    check("关流再发 end", len(ws.texts) == 1 and json.loads(ws.texts[0]).get("end")
          is True, str(ws.texts))
    asyncio.run(session._send_eos(ws))
    check("重复 eos 只发一次 end", len(ws.texts) == 1, str(ws.texts))

    # 100ms 输入块 3200 字节：跨两次 feed 必须是 5 个完整 1280 帧，不能出现 640 短帧。
    session2 = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                    session_id=SESSION_ID, frame_seconds=0.0)
    ws2 = FakeWS()
    asyncio.run(session2._send_audio(ws2, b"\x01" * 3200))
    asyncio.run(session2._send_audio(ws2, b"\x02" * 3200))
    check("100ms 块跨调用对齐", [len(one) for one in ws2.sent] == [1280] * 5,
          str([len(one) for one in ws2.sent]))
    check("对齐后无余数", session2._pending == b"", str(len(session2._pending)))


def case_factory() -> None:
    print("[4] 工厂只支持 xf_rtasr_llm，经典 IAT 明确拒绝")
    import asr_xunfei_stream as xf

    finals: list[str] = []
    partials: list[str] = []
    errors: list[str] = []
    logs: list[str] = []
    session = xf.open_stream("xf_rtasr_llm", APP_ID, API_KEY, API_SECRET,
                             final=finals.append, partial=partials.append,
                             error=errors.append, log=logs.append, tag="测试")
    check("返回未启动会话", isinstance(session, xf.XunfeiRtasrStream)
          and getattr(session, "_thread", None) is None
          and session.is_closed() is False, str(session))
    session._emit_partial("中间")
    session._emit_final("终句")
    session._fail("坏消息")
    check("回调接线", partials == ["中间"] and finals == ["终句"]
          and errors == ["坏消息"], f"{partials} {finals} {errors}")

    for service in ("xf_iat_classic", "xf_iat_llm_2", "auto"):
        try:
            xf.open_stream(service, APP_ID, API_KEY, API_SECRET)
        except xf.UnsupportedStreamService as error:
            text = str(error)
            check(f"{service} 明确拒绝", service in text and "持续流式" in text,
                  text)
        except Exception as error:  # noqa: BLE001 - 错类型也要报出来
            check(f"{service} 异常类型", False, f"{type(error).__name__}: {error}")
        else:
            check(f"{service} 不该返回会话", False, "没有抛错")

    missing = xf.open_stream("xf_rtasr_llm", "", "", "")
    try:
        missing.start(timeout=0.2)
    except RuntimeError as error:
        text = str(error)
        check("缺密钥直接报错", "缺密钥" in text and API_KEY not in text, text)
        check("缺密钥失败后会话关闭", missing.is_closed() is True, "is_closed 仍为假")
    except Exception as error:  # noqa: BLE001
        check("缺密钥异常类型", False, f"{type(error).__name__}: {error}")
    else:
        check("缺密钥不该联网", False, "没有抛错")


class ServerMessage:
    def __init__(self, payload) -> None:
        self.type = aiohttp.WSMsgType.TEXT
        self.data = payload if isinstance(payload, str) else json.dumps(
            payload, ensure_ascii=False)


class FakeWS:
    """aiohttp WS 的最小替身：记录发送，按测试脚本回包。"""

    def __init__(self, after_end: list | None = None,
                 initial: list | None = None) -> None:
        self.after_end = list(after_end or [])
        self.initial = list(initial or [])
        self.sent_bytes: list[bytes] = []
        self.sent_text: list[str] = []
        self.end_event = threading.Event()
        self._queue: asyncio.Queue = asyncio.Queue()
        self._loop: asyncio.AbstractEventLoop | None = None

    def attach(self) -> None:
        self._loop = asyncio.get_running_loop()
        for item in self.initial:
            self._queue.put_nowait(ServerMessage(item))

    def push(self, payload) -> None:
        if self._loop is None:
            raise RuntimeError("fake websocket 还没进入事件循环")
        self._loop.call_soon_threadsafe(self._queue.put_nowait, ServerMessage(payload))

    def close_stream(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._queue.put_nowait, None)

    async def receive(self):
        return await self._queue.get()

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(bytes(data))

    async def send_str(self, data: str) -> None:
        self.sent_text.append(str(data))
        try:
            payload = json.loads(data)
        except (TypeError, ValueError):
            return
        if payload.get("end") is True:
            self.end_event.set()
            for item in self.after_end:
                self._queue.put_nowait(ServerMessage(item))
            self._queue.put_nowait(None)

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._queue.get()
        if item is None:
            raise StopAsyncIteration
        return item


class FakeResponse:
    def __init__(self, ws: FakeWS) -> None:
        self.ws = ws

    async def __aenter__(self):
        self.ws.attach()
        return self.ws

    async def __aexit__(self, *_exc):
        return False


class FakeClientSession:
    def __init__(self, ws: FakeWS) -> None:
        self.ws = ws

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_exc):
        return False

    def ws_connect(self, _url, **_kwargs):
        return FakeResponse(self.ws)


def _patch_http(ws: FakeWS):
    import asr_stream

    real = asr_stream.aiohttp.ClientSession
    asr_stream.aiohttp.ClientSession = lambda **_kwargs: FakeClientSession(ws)
    return real


def _restore_http(real) -> None:
    import asr_stream

    asr_stream.aiohttp.ClientSession = real


def case_fake_stream() -> None:
    print("[5] 假 WS：中间结果、end/sessionId、终句 + ls、停止")
    import asr_xunfei_stream as xf

    final_payload = {"data": {"seg_id": 1, "ls": True,
                              **_st("今天天气不错。", "0")}}
    ws = FakeWS(after_end=[final_payload], initial=[STARTED])
    partials: list[str] = []
    finals: list[str] = []
    errors: list[str] = []
    logs: list[str] = []
    real = _patch_http(ws)
    session = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                   session_id=SESSION_ID, frame_seconds=0.0,
                                   on_partial=partials.append,
                                   on_final=finals.append, on_error=errors.append,
                                   log=logs.append, tag="测试")
    try:
        session.start(timeout=3)
        ws.push({"data": {"seg_id": 1, **_st("今天天气", "1")}})
        session.feed(_rtasr_pcm())
        check("5 个 1280 字节音频帧", wait_for(lambda: len(ws.sent_bytes) >= 5, 2)
              and [len(one) for one in ws.sent_bytes] == [1280] * 5,
              str([len(one) for one in ws.sent_bytes]))
        check("关流前不发 end", not ws.sent_text, str(ws.sent_text))
        check("收到中间结果", wait_for(lambda: partials == ["今天天气"], 2),
              str(partials))

        session.stop()
        check("停止后 is_closed", session.is_closed() is True)
        check("关流发 end", wait_for(ws.end_event.is_set, 3), "没有 end 帧")
        check("终句 + ls", wait_for(lambda: finals == ["今天天气不错。"], 3),
              str(finals))
        session.join(3)
        check("只发一次 end", len(ws.sent_text) == 1, str(ws.sent_text))
        end = json.loads(ws.sent_text[0])
        check("end 用同一个 sessionId",
              end.get("end") is True and end.get("sessionId") == SESSION_ID,
              str(end))
        check("ls 日志", any("服务端结束" in line for line in logs), str(logs))
        check("错误回调为空", errors == [], str(errors))
        before = len(ws.sent_bytes)
        session.feed(b"\x00" * 1280)
        time.sleep(0.05)
        check("停止后 feed 被丢弃", len(ws.sent_bytes) == before, "停止后还在发")
    finally:
        _restore_http(real)


def case_fake_error() -> None:
    print("[6] 假 WS：错误回调脱敏、停止")
    import asr_xunfei_stream as xf

    ws = FakeWS(after_end=[], initial=[STARTED])
    errors: list[str] = []
    real = _patch_http(ws)
    session = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                   session_id=SESSION_ID, frame_seconds=0.0,
                                   on_error=errors.append, log=lambda _m: None,
                                   tag="测试")
    try:
        session.start(timeout=3)
        ws.push({"action": "error", "code": "35001",
                 "desc": f"bad {API_KEY} wss://host/ast?signature=SIG"})
        check("收到错误回调", wait_for(lambda: bool(errors), 2), str(errors))
        text = errors[0] if errors else ""
        check("错误带错误码", "35001" in text, text)
        check("错误不含密钥/URL", API_KEY not in text and API_SECRET not in text
              and "signature=SIG" not in text and "wss://" not in text, text)
        # _run() 在连接层异常时直接把异常对象交给 on_error；这条路径也必须脱敏。
        session._on_error(RuntimeError(
            f"remote {API_KEY} wss://host/ast?signature=SIG"))
        remote = str(errors[-1]) if errors else ""
        check("远程错误回调脱敏", API_KEY not in remote and API_SECRET not in remote
              and "signature=SIG" not in remote and "wss://" not in remote, remote)
        check("错误帧让会话关闭", wait_for(session.is_closed, 2), "is_closed 仍为假")
        session.stop()
        session.join(3)
    finally:
        _restore_http(real)


def case_seg_dedupe() -> None:
    print("[7] 终句按 seg_id 去重，跨 seg 相同文本不吞")
    import asr_xunfei_stream as xf

    class Msg:
        type = aiohttp.WSMsgType.TEXT

        def __init__(self, payload) -> None:
            self.data = json.dumps(payload, ensure_ascii=False)

    def final(seg_id: int, text: str) -> dict:
        return {"action": "result", "data": {"seg_id": seg_id, **_st(text, "0")}}

    finals: list[str] = []
    session = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                   on_final=finals.append, log=lambda _m: None)
    asyncio.run(session._handle(Msg(final(2, "同一句"))))
    asyncio.run(session._handle(Msg(final(1, "同一句"))))
    check("不同 seg 相同文本都回调", finals == ["同一句", "同一句"], str(finals))
    asyncio.run(session._handle(Msg(final(1, "同一句"))))
    check("同 seg 重发被去重", finals == ["同一句", "同一句"], str(finals))

    ordered: list[str] = []
    other = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                 on_final=ordered.append, log=lambda _m: None)
    asyncio.run(other._handle(Msg(final(2, "后到的第二句"))))
    asyncio.run(other._handle(Msg(final(1, "先说的第一句"))))
    check("乱序终句按到达顺序都回调",
          ordered == ["后到的第二句", "先说的第一句"], str(ordered))


def case_handshake_and_stop() -> None:
    print("[8] RTASR started 握手确认 / 无音频 stop 不发 end")
    import asr_xunfei_stream as xf

    ws = FakeWS(initial=[STARTED])
    real = _patch_http(ws)
    try:
        session = xf.XunfeiRtasrStream(
            APP_ID, API_KEY, API_SECRET, session_id=SESSION_ID,
            handshake_timeout=0.5, frame_seconds=0.0, log=lambda _m: None)
        session.start(timeout=2)
        check("收到 started 才算 start 成功", not session.is_closed())
        session.stop()
        time.sleep(0.1)
        check("无音频 stop 不发 end", ws.sent_text == [], str(ws.sent_text))
        ws.close_stream()
        session.join(2)
    finally:
        _restore_http(real)

    # 没有 started：start 必须失败，不能只凭 TCP/WS 建连就成功。
    no_ready = FakeWS(initial=[])
    real = _patch_http(no_ready)
    try:
        session = xf.XunfeiRtasrStream(
            APP_ID, API_KEY, API_SECRET, handshake_timeout=0.2,
            frame_seconds=0.0, log=lambda _m: None)
        try:
            session.start(timeout=2)
        except RuntimeError as error:
            check("无 started 握手失败", "started" in str(error)
                  or "握手" in str(error), str(error))
        except Exception as error:  # noqa: BLE001
            check("无 started 异常类型", False, f"{type(error).__name__}: {error}")
        else:
            check("无 started 不该成功", False, "start 返回了")
        check("握手失败后会话关闭", session.is_closed() is True, "is_closed 仍为假")
    finally:
        _restore_http(real)

    # 握手阶段收到 error：start 失败，且错误文字不带密钥。
    error_ws = FakeWS(initial=[{
        "action": "error", "code": "35001",
        "desc": f"bad {API_KEY} wss://host/ast?signature=SIG",
    }])
    real = _patch_http(error_ws)
    try:
        session = xf.XunfeiRtasrStream(
            APP_ID, API_KEY, API_SECRET, handshake_timeout=0.5,
            frame_seconds=0.0, log=lambda _m: None)
        try:
            session.start(timeout=2)
        except RuntimeError as error:
            text = str(error)
            check("握手 error 失败", "35001" in text, text)
            check("握手 error 脱敏", API_KEY not in text
                  and "signature=SIG" not in text and "wss://" not in text, text)
        except Exception as error:  # noqa: BLE001
            check("握手 error 类型", False, f"{type(error).__name__}: {error}")
        else:
            check("握手 error 不该成功", False, "start 返回了")
    finally:
        _restore_http(real)

    # started 之前先来 result：不能当握手成功，也不能冒充终句回调。
    early_ws = FakeWS(initial=[{"action": "result",
                                "data": {"seg_id": 1, **_st("早到", "0")}}])
    finals: list[str] = []
    real = _patch_http(early_ws)
    try:
        session = xf.XunfeiRtasrStream(
            APP_ID, API_KEY, API_SECRET, handshake_timeout=0.2,
            frame_seconds=0.0, on_final=finals.append, log=lambda _m: None)
        try:
            session.start(timeout=2)
        except RuntimeError as error:
            check("result 早到握手失败", "started" in str(error)
                  or "握手" in str(error), str(error))
        except Exception as error:  # noqa: BLE001
            check("result 早到异常类型", False, f"{type(error).__name__}: {error}")
        else:
            check("result 早到不该成功", False, "start 返回了")
        check("result 早到不算终句", finals == [], str(finals))
    finally:
        _restore_http(real)


def case_real_started_handshake() -> None:
    print("[10] 真实云端 started（data.action / msg_type=action）握手")
    import asr_xunfei_stream as xf

    string_payload = dict(REAL_STARTED)
    string_payload["data"] = json.dumps(REAL_STARTED["data"], ensure_ascii=False)
    for label, payload in (("dict", REAL_STARTED), ("JSON 字符串", string_payload)):
        ws = FakeWS(initial=[payload])
        real = _patch_http(ws)
        session = xf.XunfeiRtasrStream(
            APP_ID, API_KEY, API_SECRET, session_id=SESSION_ID,
            handshake_timeout=0.5, frame_seconds=0.0, log=lambda _m: None)
        try:
            session.start(timeout=2)
            check(f"真实 started 握手成功（{label}）", not session.is_closed())
            session.stop()
            time.sleep(0.05)
            check(f"真实 started 无音频不发 end（{label}）",
                  ws.sent_text == [], str(ws.sent_text))
            ws.close_stream()
            session.join(2)
        except Exception as error:  # noqa: BLE001
            check(f"真实 started 握手（{label}）", False,
                  f"{type(error).__name__}: {error}")
        finally:
            _restore_http(real)


def case_redact_run() -> None:
    print("[9] log / on_error / _run 断开日志都脱敏")
    import asr_xunfei_stream as xf

    logs: list[str] = []
    errors: list[str] = []
    session = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                   log=logs.append, on_error=errors.append)

    async def boom():
        session._ready.set()
        raise RuntimeError(f"断开 {API_KEY} wss://host/ast?signature=SIG")

    session._main = boom
    session._run()
    text = " ".join(logs)
    check("_run 断开日志脱敏", API_KEY not in text and API_SECRET not in text
          and "signature=SIG" not in text and "wss://" not in text, text)
    remote = str(errors[-1]) if errors else ""
    check("_run 断开错误脱敏", API_KEY not in remote and API_SECRET not in remote
          and "signature=SIG" not in remote and "wss://" not in remote, remote)


def case_classic_iat() -> None:
    print("[7] 经典 IAT：官方 eos / 签名 / 分帧与结束")
    import asr_xunfei_stream as xf

    moment = datetime(2023, 11, 14, 12, 0, 0, tzinfo=UTC)
    url = xf.build_iat_url(API_KEY, API_SECRET, now=moment)
    parsed = urllib.parse.urlparse(url)
    query = _query(url)
    check("地址对", (parsed.scheme, parsed.netloc, parsed.path)
          == ("wss", "ws-api.xfyun.cn", "/v2/iat"), url[:80])
    check("date 是 GMT", query.get("date") == "Tue, 14 Nov 2023 12:00:00 GMT",
          str(query.get("date")))
    authorization = base64.b64decode(query.get("authorization", "")).decode()
    origin = (f"host: ws-api.xfyun.cn\ndate: {query.get('date')}\n"
              "GET /v2/iat HTTP/1.1")
    signature = base64.b64encode(
        hmac.new(API_SECRET.encode(), origin.encode(), hashlib.sha256).digest()
    ).decode()
    check("HMAC-SHA256 签名可复算",
          f'api_key="{API_KEY}"' in authorization
          and f'signature="{signature}"' in authorization, authorization[:100])

    pcm = _rtasr_pcm()[:3000]
    frames = list(xf.iat_frames(APP_ID, pcm))
    business = frames[0].get("business") or {}
    check("首帧带 common/business/data", frames[0].get("common", {}).get("app_id")
          == APP_ID and frames[0].get("data", {}).get("status") == 0, str(frames[0]))
    check("用官方 eos=2000", business.get("eos") == 2000, str(business))
    check("不再发 vad_eos", "vad_eos" not in business, str(business))
    audio = frames[1:]
    pieces = [base64.b64decode(frame["data"]["audio"]) for frame in audio]
    check("音频帧 1280 字节", [len(one) for one in pieces] == [1280, 1280, 440],
          str([len(one) for one in pieces]))
    check("拼回原文", b"".join(pieces) == pcm, "分帧内容不一致")
    check("status 0/1/2 正确收尾",
          [frame["data"]["status"] for frame in audio] == [1, 1, 2],
          str([frame["data"]["status"] for frame in audio]))
    empty = list(xf.iat_frames(APP_ID, b""))
    check("空音频也有结束帧", len(empty) == 2
          and empty[1]["data"]["status"] == 2 and empty[1]["data"]["audio"] == "",
          str(empty))

    event = xf.parse_iat_message(_classic_result("你好", 2))
    check("经典终句解析", event.text == "你好" and event.status == 2, str(event))
    error = xf.parse_iat_message(
        {"code": 10163, "message": f"bad {API_KEY} signature=SIG"},
        secrets=(API_KEY, API_SECRET))
    check("经典错误脱敏", "10163" in error.error and API_KEY not in error.error
          and "signature=SIG" not in error.error, error.error)


class FakeSocket:
    def __init__(self, responses: list, error_after: BaseException | None = None) -> None:
        self.responses = list(responses)
        self.error_after = error_after
        self.sent: list = []
        self.closed = False

    def send(self, data) -> None:
        self.sent.append(data)

    def send_binary(self, data) -> None:
        self.sent.append(bytes(data))

    def recv(self) -> str:
        if self.responses:
            return self.responses.pop(0)
        if self.error_after is not None:
            raise self.error_after
        return ""

    def close(self) -> None:
        self.closed = True


def _fake_websocket(socket: FakeSocket, captured: dict):
    module = types.ModuleType("websocket")

    def create_connection(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return socket

    module.create_connection = create_connection
    return module


def _with_websocket(module, func):
    previous = sys.modules.get("websocket")
    sys.modules["websocket"] = module
    try:
        return func()
    finally:
        if previous is None:
            sys.modules.pop("websocket", None)
        else:
            sys.modules["websocket"] = previous


def case_fallback_classic() -> None:
    print("[8] 整段兜底：经典 IAT 复用协议函数")
    import asr_upload

    pcm = _rtasr_pcm()[:3000]
    socket = FakeSocket([json.dumps(_classic_result("你", 1), ensure_ascii=False),
                         json.dumps(_classic_result("好", 2), ensure_ascii=False)])
    captured: dict = {}
    module = _fake_websocket(socket, captured)

    def run() -> str:
        return asr_upload._xunfei_classic(APP_ID, API_KEY, API_SECRET, pcm)

    real_pause = getattr(asr_upload, "_xunfei_pause", None)
    pauses: list[float] = []
    if real_pause is not None:
        asr_upload._xunfei_pause = pauses.append
    try:
        text = _with_websocket(module, run)
        check("经典兜底出字", text == "你好", repr(text))
        check("兜底地址对", str(captured.get("url", "")).startswith(
            "wss://ws-api.xfyun.cn/v2/iat?"), str(captured.get("url"))[:80])
        check("经典兜底默认 TLS 校验",
              "sslopt" not in captured.get("kwargs", {}),
              str(captured.get("kwargs")))
        check("经典兜底 40ms 节奏", pauses == [0.04, 0.04, 0.04], str(pauses))
        sent = [json.loads(one) for one in socket.sent]
        business = sent[0].get("business") or {}
        check("兜底 eos=2000 / 无 vad_eos",
              business.get("eos") == 2000 and "vad_eos" not in business, str(business))
        audio = [base64.b64decode(frame["data"]["audio"]) for frame in sent[1:]]
        check("兜底 1280 字节切片", [len(one) for one in audio] == [1280, 1280, 440],
              str([len(one) for one in audio]))
        check("兜底最后 status=2", sent[-1]["data"]["status"] == 2,
              str(sent[-1]))
        check("兜底关连接", socket.closed is True, "没有 close")
    except Exception as error:  # noqa: BLE001 - 失败要能看出是哪一步
        check("经典兜底执行", False, f"{type(error).__name__}: {error}")
    finally:
        if real_pause is not None:
            asr_upload._xunfei_pause = real_pause

    bad_socket = FakeSocket([json.dumps(
        {"code": 10163, "message": f"bad {API_KEY} signature=SIG"}, ensure_ascii=False)])
    bad_capture: dict = {}
    bad_module = _fake_websocket(bad_socket, bad_capture)

    def run_bad() -> str:
        return asr_upload._xunfei_classic(APP_ID, API_KEY, API_SECRET, pcm)

    try:
        _with_websocket(bad_module, run_bad)
    except RuntimeError as error:
        text = str(error)
        check("兜底错误脱敏", "10163" in text and API_KEY not in text
              and "signature=SIG" not in text, text)
    except Exception as error:  # noqa: BLE001
        check("兜底错误类型", False, f"{type(error).__name__}: {error}")
    else:
        check("兜底错误没抛", False, "错误码没抛出来")


def case_fallback_rtasr() -> None:
    print("[9] 整段兜底：RTASR 复用协议函数、end 只在收尾")
    import asr_upload

    pcm = _rtasr_pcm()[:2560]
    socket = FakeSocket([
        json.dumps({"data": {"seg_id": 1, **_st("你好", "1")}},
                   ensure_ascii=False),
        json.dumps({"data": {"seg_id": 1, "ls": True, **_st("你好世界", "0")}},
                   ensure_ascii=False),
    ])
    captured: dict = {}
    module = _fake_websocket(socket, captured)

    def run() -> str:
        return asr_upload._xunfei_rtasr_llm(APP_ID, API_KEY, API_SECRET, pcm)

    real_pause = getattr(asr_upload, "_xunfei_pause", None)
    pauses: list[float] = []
    if real_pause is not None:
        asr_upload._xunfei_pause = pauses.append
    try:
        text = _with_websocket(module, run)
        check("RTASR 兜底出终句", text == "你好世界", repr(text))
        check("RTASR 兜底默认 TLS 校验",
              "sslopt" not in captured.get("kwargs", {}),
              str(captured.get("kwargs")))
        check("RTASR 兜底 40ms 节奏", pauses == [0.04, 0.04], str(pauses))
        url = str(captured.get("url", ""))
        query = _query(url)
        unsigned = {key: value for key, value in query.items()
                    if key != "signature"}
        origin = "&".join(
            f"{urllib.parse.quote(str(key))}={urllib.parse.quote(str(value))}"
            for key, value in sorted(unsigned.items()))
        expected = base64.b64encode(
            hmac.new(API_SECRET.encode(), origin.encode(), hashlib.sha1).digest()
        ).decode()
        check("兜底签名可复算", query.get("signature") == expected, url[:100])
        binary = [one for one in socket.sent if isinstance(one, bytes)]
        text_frames = [one for one in socket.sent if not isinstance(one, bytes)]
        check("兜底 1280 字节切片", [len(one) for one in binary] == [1280, 1280],
              str([len(one) for one in binary]))
        check("兜底只发一次 end", len(text_frames) == 1, str(text_frames))
        end = json.loads(text_frames[0])
        check("end 的 sessionId 和 URL 一致",
              end.get("sessionId") == query.get("uuid"), f"{end} {query.get('uuid')}")
        check("兜底关连接", socket.closed is True, "没有 close")
    except Exception as error:  # noqa: BLE001
        check("RTASR 兜底执行", False, f"{type(error).__name__}: {error}")
    finally:
        if real_pause is not None:
            asr_upload._xunfei_pause = real_pause

    bad_socket = FakeSocket([json.dumps(
        {"action": "error", "code": "35001",
         "desc": f"bad {API_KEY} wss://host/ast?signature=SIG"},
        ensure_ascii=False)])
    bad_module = _fake_websocket(bad_socket, {})

    def run_bad() -> str:
        return asr_upload._xunfei_rtasr_llm(APP_ID, API_KEY, API_SECRET, pcm)

    try:
        _with_websocket(bad_module, run_bad)
    except RuntimeError as error:
        text = str(error)
        check("RTASR 兜底错误脱敏", "35001" in text and API_KEY not in text
              and "signature=SIG" not in text and "wss://" not in text, text)
    except Exception as error:  # noqa: BLE001
        check("RTASR 兜底错误类型", False, f"{type(error).__name__}: {error}")
    else:
        check("RTASR 兜底错误没抛", False, "错误码没抛出来")


def _rtasr_partial_frame(seg_id: int) -> str:
    return json.dumps({"action": "result",
                       "data": {"seg_id": seg_id, **_st("中", "1")}},
                      ensure_ascii=False)


def case_fallback_robustness() -> None:
    print("[10] 整段兜底：无 400 帧截断、网络失败保留已收终句")
    import asr_upload

    real_pause = getattr(asr_upload, "_xunfei_pause", None)
    if real_pause is not None:
        asr_upload._xunfei_pause = lambda _seconds: None
    try:
        responses = [_rtasr_partial_frame(index) for index in range(401)]
        responses.append(json.dumps(
            {"action": "result",
             "data": {"seg_id": 999, "ls": True, **_st("超过四百帧后的终句", "0")}},
            ensure_ascii=False))
        socket = FakeSocket(responses)
        module = _fake_websocket(socket, {})
        try:
            text = _with_websocket(module, lambda: asr_upload._xunfei_rtasr_llm(
                APP_ID, API_KEY, API_SECRET, _rtasr_pcm()[:2560]))
            check("RTASR 不再 400 帧截断", text == "超过四百帧后的终句", repr(text))
        except Exception as error:  # noqa: BLE001
            check("RTASR 400 帧外执行", False, f"{type(error).__name__}: {error}")

        final_only = json.dumps(
            {"action": "result", "data": {"seg_id": 5, **_st("已收终句", "0")}},
            ensure_ascii=False)
        socket = FakeSocket([final_only], error_after=RuntimeError(
            f"network {API_KEY} wss://host/ast?signature=SIG"))
        module = _fake_websocket(socket, {})
        try:
            text = _with_websocket(module, lambda: asr_upload._xunfei_rtasr_llm(
                APP_ID, API_KEY, API_SECRET, _rtasr_pcm()[:1280]))
            check("RTASR 网络失败保留已收终句", text == "已收终句", repr(text))
        except Exception as error:  # noqa: BLE001
            check("RTASR 网络失败不该丢终句", False,
                  f"{type(error).__name__}: {error}")

        socket = FakeSocket([json.dumps(_classic_result("已收半句", 1),
                                        ensure_ascii=False)],
                            error_after=RuntimeError(
                                f"network {API_KEY} signature=SIG"))
        module = _fake_websocket(socket, {})
        try:
            text = _with_websocket(module, lambda: asr_upload._xunfei_classic(
                APP_ID, API_KEY, API_SECRET, _rtasr_pcm()[:1280]))
            check("经典 IAT 网络失败保留已收文本", text == "已收半句", repr(text))
        except Exception as error:  # noqa: BLE001
            check("经典 IAT 网络失败不该丢文本", False,
                  f"{type(error).__name__}: {error}")
    finally:
        if real_pause is not None:
            asr_upload._xunfei_pause = real_pause


def case_spark_tls() -> None:
    print("[11] 星火 WebSocket 恢复默认 TLS 校验")
    import asr_upload

    socket = FakeSocket([])
    captured: dict = {}
    module = _fake_websocket(socket, captured)
    try:
        text = _with_websocket(module, lambda: asr_upload._xunfei_spark(
            APP_ID, API_KEY, API_SECRET, _rtasr_pcm()[:1280]))
        check("星火空结果", text == "", repr(text))
        check("星火默认 TLS 校验", "sslopt" not in captured.get("kwargs", {}),
              str(captured.get("kwargs")))
    except Exception as error:  # noqa: BLE001
        check("星火 TLS 执行", False, f"{type(error).__name__}: {error}")


def case_warmup_and_explain() -> None:
    print("[12] warmup 按实际服务分流 / explain 显式 vendor")
    import asr_upload
    import asr_xunfei_stream as xf
    from lib import settings

    real_get = settings.get
    real_conn = asr_upload._conn
    values = {"voice.asr_vendor": "xunfei", "voice.asr_mode": "stream",
              "voice.asr_service": "xf_rtasr_llm"}
    settings.get = lambda key, default=None: values.get(key, default)
    asr_upload._conn = lambda: {"kind": "xunfei_iat_ws",
                                "type": "xunfei_iat_ws"}
    try:
        for service, host in (("xf_rtasr_llm", xf.RTASR_HOST),
                              ("xf_iat_classic", xf.IAT_HOST),
                              ("xf_iat_llm_2", asr_upload.XUNFEI_HOST),
                              ("auto", xf.RTASR_HOST)):
            values["voice.asr_service"] = service
            got = asr_upload.warmup_host()
            check(f"warmup {service}", got == host, f"{got} != {host}")
    finally:
        settings.get = real_get
        asr_upload._conn = real_conn

    real_keys = asr_upload._asr_keys
    real_run = asr_upload._run_service
    asr_upload._asr_keys = lambda _vendor: {"app_id": "a", "api_key": "b",
                                            "api_secret": "c"}

    def boom(_service, _keys, _pcm):
        raise RuntimeError("35002 欠费")

    asr_upload._run_service = boom
    try:
        try:
            asr_upload.recognize_by_matrix("stream", "xunfei", "xf_rtasr_llm",
                                           b"\x00\x00")
        except RuntimeError as error:
            text = str(error)
            check("explain 显式 vendor", "讯飞原始错误码 35002" in text
                  and "账号欠费" not in text, text)
        except Exception as error:  # noqa: BLE001
            check("explain 异常类型", False, f"{type(error).__name__}: {error}")
        else:
            check("explain 没抛错", False, "全部失败却没抛错")
    finally:
        asr_upload._asr_keys = real_keys
        asr_upload._run_service = real_run


def case_recognize_xunfei_redaction() -> None:
    print("[10] 讯飞整段入口的日志也要脱敏")
    import contextlib
    import io

    import numpy as np

    import asr_upload

    wav = asr_upload._wav_bytes(np.zeros(160, dtype=np.float32))
    names = ("_xunfei_rtasr_llm", "_xunfei_spark", "_xunfei_classic")
    originals = {name: getattr(asr_upload, name) for name in names}

    def boom(*_args, **_kwargs):
        raise RuntimeError(f"bad {API_KEY} wss://host/ast?signature=SIG")

    for name in names:
        setattr(asr_upload, name, boom)
    output = io.StringIO()
    try:
        with contextlib.redirect_stdout(output):
            try:
                asr_upload._recognize_xunfei(
                    {"key": APP_ID, "key2": API_KEY, "key3": API_SECRET}, wav)
            except RuntimeError:
                pass
    finally:
        for name, func in originals.items():
            setattr(asr_upload, name, func)
    text = output.getvalue()
    check("讯飞入口日志脱敏", API_KEY not in text and API_SECRET not in text
          and "signature=SIG" not in text and "wss://" not in text, text[:160])


def _fake_websocket_failing(message: str):
    module = types.ModuleType("websocket")

    def create_connection(url, **_kwargs):
        raise RuntimeError(f"{message} {url}")

    module.create_connection = create_connection
    return module


def case_connection_errors() -> None:
    print("[11] 连接错误也不能带密钥/签名 URL")
    import asr_upload

    for name, run in (
        ("经典 IAT", lambda: asr_upload._xunfei_classic(
            APP_ID, API_KEY, API_SECRET, _rtasr_pcm()[:1280])),
        ("RTASR", lambda: asr_upload._xunfei_rtasr_llm(
            APP_ID, API_KEY, API_SECRET, _rtasr_pcm()[:1280])),
    ):
        module = _fake_websocket_failing("connect failed")
        try:
            _with_websocket(module, run)
        except RuntimeError as error:
            text = str(error)
            check(f"{name} 连接错误脱敏", API_KEY not in text
                  and API_SECRET not in text and "wss://" not in text
                  and "authorization=" not in text, text)
        except Exception as error:  # noqa: BLE001
            check(f"{name} 连接错误类型", False, f"{type(error).__name__}: {error}")
        else:
            check(f"{name} 连接错误没抛", False, "连接失败却没抛错")

    import asr_stream
    import asr_xunfei_stream as xf

    class FailingSession(FakeClientSession):
        def ws_connect(self, url, **_kwargs):
            raise RuntimeError(f"connect failed {url}")

    ws = FakeWS()
    real = asr_stream.aiohttp.ClientSession
    asr_stream.aiohttp.ClientSession = lambda **_kwargs: FailingSession(ws)
    session = xf.XunfeiRtasrStream(APP_ID, API_KEY, API_SECRET,
                                   session_id=SESSION_ID, log=lambda _m: None)
    try:
        session.start(timeout=1.0)
    except RuntimeError as error:
        text = str(error)
        check("持续流连接错误脱敏", API_KEY not in text and API_SECRET not in text
              and "wss://" not in text and "signature=" not in text, text)
    except Exception as error:  # noqa: BLE001
        check("持续流连接错误类型", False, f"{type(error).__name__}: {error}")
    else:
        check("持续流连接错误没抛", False, "连接失败却没抛错")
    finally:
        asr_stream.aiohttp.ClientSession = real
        session.stop()
        session.join(1)


def main() -> int:
    case_rtasr_url()
    case_rtasr_parse()
    case_frames()
    case_factory()
    case_fake_stream()
    case_fake_error()
    case_seg_dedupe()
    case_handshake_and_stop()
    case_real_started_handshake()
    case_redact_run()
    case_classic_iat()
    case_fallback_classic()
    case_fallback_rtasr()
    case_fallback_robustness()
    case_spark_tls()
    case_warmup_and_explain()
    case_recognize_xunfei_redaction()
    case_connection_errors()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("讯飞流式/兜底协议测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
