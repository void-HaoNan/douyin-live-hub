"""POST /asr/probe：真实账号/服务探测的响应合同、状态分类、并发、超时与清理。

所有探测都用假握手/假 WS/假 `_run_service`：
- 不联网、不读真实密钥、不写真实配置、不启动进程；
- 覆盖未接入、仅整段、缺密钥、已开通、未开通、密钥错误、额度不足、
  协议不支持、普通网络错误；
- 覆盖超时后的有界返回与 stop/join 清理；
- 覆盖 auto 不返回虚构服务、路由注册和错误脱敏。

运行：`python -X utf8 tests/test_asr_probe.py`
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import websocket

import asr_tencent_stream
import asr_upload
import hub_handlers_controls as handlers
from lib import asr_matrix

GOOD_KEYS = {
    "tencent": {"app_id": "app-id", "secret_id": "secret-id", "secret_key": "secret-key"},
    "xunfei": {"app_id": "app-id", "api_key": "api-key", "api_secret": "api-secret"},
    "doubao": {"token": "doubao-token"},
}

TENCENT_ENGINE = {
    "tx_stream_2": "16k_zh_en_2.0",
    "tx_stream_1": "16k_zh_en",
    "tx_stream_generic": "16k_zh",
}


class FakeRequest:
    def __init__(self, payload: dict):
        self._payload = payload

    async def json(self, loads=json.loads):
        return self._payload


class FakeSession:
    """只记录生命周期，不建任何连接。"""

    def __init__(self, error: Exception | None = None, delay: float = 0.0):
        self.error = error
        self.delay = delay
        self.started = 0
        self.stopped = 0
        self.joined = 0
        self.start_timeout = None

    def start(self, timeout: float = 10.0) -> None:
        self.started += 1
        self.start_timeout = timeout
        if self.delay:
            time.sleep(self.delay)
        if self.error is not None:
            raise self.error

    def stop(self) -> None:
        self.stopped += 1

    def join(self, timeout=None) -> None:
        self.joined += 1

    def is_closed(self) -> bool:
        return True


async def body_of(response) -> dict:
    raw = response.text
    if callable(raw):
        raw = await raw()
    return json.loads(raw)


async def call(payload: dict):
    return await handlers.handle_asr_probe(FakeRequest(payload))


def check(failures: list, name: str, condition, detail: str = "") -> None:
    if not condition:
        failures.append(f"{name}：{detail}")


def statuses(body: dict) -> dict:
    return {key: value.get("status") for key, value in (body.get("results") or {}).items()}


def allowed(body: dict) -> dict:
    return {key: value.get("allowed") for key, value in (body.get("results") or {}).items()}


def kinds(body: dict) -> dict:
    return {key: value.get("kind") for key, value in (body.get("results") or {}).items()}


async def test_default_chain_and_success(failures: list) -> None:
    calls = []

    def fake_probe(app_id, secret_id, secret_key, engine):
        calls.append(engine)
        return True, ""

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_tencent_stream, "engine_probe", fake_probe):
        response = await call({"vendor": "tencent", "mode": "stream"})
        body = await body_of(response)

    expected = asr_matrix.chain("tencent", "stream", "auto")
    check(failures, "默认链顺序", list(body.get("results") or {}) == expected,
          f"{list(body.get('results') or {})} != {expected}")
    check(failures, "默认链调用真实引擎", calls == [TENCENT_ENGINE[key] for key in expected],
          str(calls))
    check(failures, "顶层合同", set(body) == {"ok", "vendor", "mode", "checked_at",
                                              "authorization", "results"},
          str(sorted(body)))
    check(failures, "ok", body.get("ok") is True, str(body))
    check(failures, "vendor", body.get("vendor") == "tencent", str(body))
    check(failures, "mode", body.get("mode") == "stream", str(body))
    check(failures, "checked_at", isinstance(body.get("checked_at"), (int, float))
          and float(body["checked_at"]) > 0, str(body.get("checked_at")))
    for service in expected:
        item = body["results"][service]
        check(failures, f"{service} 成功状态", item.get("status") == "已开通", str(item))
        check(failures, f"{service} 成功 allowed", item.get("allowed") is True, str(item))
        check(failures, f"{service} 成功 kind", item.get("kind") == "granted", str(item))
        check(failures, f"{service} 成功 message", bool(item.get("message")), str(item))
        check(failures, f"{service} authorization", body["authorization"].get(service) == "已开通",
              str(body["authorization"]))
        check(failures, f"{service} 只有四个字段",
              set(item) == {"allowed", "status", "kind", "message"}, str(sorted(item)))


async def test_wired_segment_and_missing_keys(failures: list) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("未接入/仅整段/缺密钥时不允许发起网络探测")

    empty_keys = {"tencent": {"app_id": "", "secret_id": "", "secret_key": ""},
                  "xunfei": {"app_id": "", "api_key": "", "api_secret": ""},
                  "doubao": {"token": ""}}
    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(empty_keys[vendor])), \
            mock.patch.object(asr_upload, "_run_service", forbidden), \
            mock.patch.object(asr_tencent_stream, "engine_probe", forbidden), \
            mock.patch.object(handlers, "_make_xunfei_rtasr_session", forbidden), \
            mock.patch.object(handlers, "_make_doubao_stream_session", forbidden):
        response = await call({
            "vendor": "xunfei", "mode": "stream",
            "services": ["xf_iat_llm_2", "xf_iat_classic", "xf_rtasr_llm"],
            "require_continuous": True,
        })
        body = await body_of(response)

    check(failures, "未接入", body["results"]["xf_iat_llm_2"]["status"] == "未接入",
          str(body["results"]["xf_iat_llm_2"]))
    check(failures, "未接入 allowed", body["results"]["xf_iat_llm_2"]["allowed"] is False,
          str(body["results"]["xf_iat_llm_2"]))
    check(failures, "未接入 kind", body["results"]["xf_iat_llm_2"]["kind"] == "not_wired",
          str(body["results"]["xf_iat_llm_2"]))
    check(failures, "仅整段", body["results"]["xf_iat_classic"]["status"] == "仅整段",
          str(body["results"]["xf_iat_classic"]))
    check(failures, "仅整段 allowed", body["results"]["xf_iat_classic"]["allowed"] is False,
          str(body["results"]["xf_iat_classic"]))
    check(failures, "仅整段 kind", body["results"]["xf_iat_classic"]["kind"] == "segment_only",
          str(body["results"]["xf_iat_classic"]))
    check(failures, "缺密钥", body["results"]["xf_rtasr_llm"]["status"] == "密钥错误",
          str(body["results"]["xf_rtasr_llm"]))
    check(failures, "缺密钥 allowed", body["results"]["xf_rtasr_llm"]["allowed"] is False,
          str(body["results"]["xf_rtasr_llm"]))
    check(failures, "authorization 同步", body["authorization"] == statuses(body),
          str(body["authorization"]))


async def test_tencent_status_mapping(failures: list) -> None:
    outcomes = {
        "16k_zh_en_2.0": (False, "4003 UserNotRegistered 服务未开通"),
        "16k_zh_en": (False, "4004 Resource pack 资源包耗尽"),
        "16k_zh": RuntimeError("腾讯流式 16k_zh 鉴权失败或签名错误（腾讯原始信息：4002 AuthFailure）"),
    }

    def fake_probe(app_id, secret_id, secret_key, engine):
        outcome = outcomes[engine]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_tencent_stream, "engine_probe", fake_probe):
        response = await call({"vendor": "tencent", "mode": "stream"})
        body = await body_of(response)

    expected = {"tx_stream_2": ("未开通", "unauthorized"),
                "tx_stream_1": ("额度不足", "quota"),
                "tx_stream_generic": ("密钥错误", "credentials")}
    for service, (status, kind) in expected.items():
        item = body["results"][service]
        check(failures, f"腾讯 {service} 状态", item["status"] == status, str(item))
        check(failures, f"腾讯 {service} allowed", item["allowed"] is False, str(item))
        check(failures, f"腾讯 {service} kind", item["kind"] == kind, str(item))
        check(failures, f"腾讯 {service} authorization", body["authorization"][service] == status,
              str(body["authorization"]))


async def test_tencent_network_and_protocol(failures: list) -> None:
    outcomes = {
        "16k_zh_en_2.0": (False, "连接失败：timed out"),
        "16k_zh_en": RuntimeError("腾讯流式 16k_zh Not support engine"),
        "16k_zh": (False, "4005 账号欠费"),
    }

    def fake_probe(app_id, secret_id, secret_key, engine):
        outcome = outcomes[engine]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_tencent_stream, "engine_probe", fake_probe):
        response = await call({"vendor": "tencent", "mode": "stream"})
        body = await body_of(response)

    network = body["results"]["tx_stream_2"]
    check(failures, "网络错误状态", network["status"] == "连接失败", str(network))
    check(failures, "网络错误 allowed 必须为 true", network["allowed"] is True, str(network))
    check(failures, "网络错误 kind", network["kind"] == "network", str(network))
    protocol = body["results"]["tx_stream_1"]
    check(failures, "协议不支持", protocol["status"] == "协议不支持", str(protocol))
    check(failures, "协议不支持 allowed", protocol["allowed"] is False, str(protocol))
    check(failures, "协议不支持 kind", protocol["kind"] == "protocol", str(protocol))
    quota = body["results"]["tx_stream_generic"]
    check(failures, "欠费归额度", quota["status"] == "额度不足", str(quota))
    check(failures, "欠费 allowed", quota["allowed"] is False, str(quota))


async def test_tencent_engine_probe_fake_ws(failures: list) -> None:
    """走真实 engine_probe 代码，只把 WebSocket 换成假连接（不联网）。"""
    created = []

    class FakeConn:
        def __init__(self, frame):
            self.frame = frame
            self.closed = 0

        def recv(self):
            return self.frame

        def close(self):
            self.closed += 1

    def fake_create(url, timeout=None):
        conn = FakeConn(created[-1]["frame"])
        created[-1].update({"url": url, "timeout": timeout, "conn": conn})
        return conn

    cases = [
        ('{"code":0}', "已开通", "granted", True),
        ('{"code":4003,"message":"UserNotRegistered"}', "未开通", "unauthorized", False),
        ('{"code":4002,"message":"AuthFailure"}', "密钥错误", "credentials", False),
    ]
    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(websocket, "create_connection", fake_create):
        for frame, status, kind, is_allowed in cases:
            created.append({"frame": frame})
            response = await call({"vendor": "tencent", "mode": "stream",
                                   "services": ["tx_stream_2"]})
            body = await body_of(response)
            item = body["results"]["tx_stream_2"]
            check(failures, f"腾讯假 WS {frame} 状态", item["status"] == status, str(item))
            check(failures, f"腾讯假 WS {frame} kind", item["kind"] == kind, str(item))
            check(failures, f"腾讯假 WS {frame} allowed",
                  item["allowed"] is is_allowed, str(item))
            check(failures, f"腾讯假 WS {frame} 关闭连接",
                  created[-1]["conn"].closed == 1, str(created[-1]["conn"].closed))
            check(failures, f"腾讯假 WS {frame} URL",
                  str(created[-1]["url"]).startswith("wss://asr.cloud.tencent.com/asr/v2/"),
                  str(created[-1]["url"]))


async def test_xunfei_rtasr_handshake_and_cleanup(failures: list) -> None:
    sessions = []

    def make(keys, timeout):
        session = FakeSession()
        sessions.append(session)
        return session

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(handlers, "_make_xunfei_rtasr_session", make):
        response = await call({"vendor": "xunfei", "mode": "stream",
                               "services": ["xf_rtasr_llm"]})
        body = await body_of(response)

    item = body["results"]["xf_rtasr_llm"]
    check(failures, "讯飞 RTASR 已开通", item["status"] == "已开通" and item["allowed"] is True,
          str(item))
    check(failures, "讯飞 RTASR started", sessions and sessions[0].started == 1, str(item))
    check(failures, "讯飞 RTASR stop", sessions and sessions[0].stopped == 1, str(item))
    check(failures, "讯飞 RTASR join", sessions and sessions[0].joined == 1, str(item))

    sessions.clear()

    def make_error(keys, timeout):
        session = FakeSession(RuntimeError("讯飞实时转写错误 35001：APPID / APIKey / APISecret 不匹配"))
        sessions.append(session)
        return session

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(handlers, "_make_xunfei_rtasr_session", make_error):
        response = await call({"vendor": "xunfei", "mode": "stream",
                               "services": ["xf_rtasr_llm"]})
        body = await body_of(response)

    item = body["results"]["xf_rtasr_llm"]
    check(failures, "讯飞密钥错误", item["status"] == "密钥错误" and item["allowed"] is False,
          str(item))
    check(failures, "讯飞错误后 stop", sessions[0].stopped == 1, str(item))
    check(failures, "讯飞错误后 join", sessions[0].joined == 1, str(item))

    sessions.clear()

    def make_unknown(keys, timeout):
        session = FakeSession(RuntimeError("服务端返回了未分类的错误"))
        sessions.append(session)
        return session

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(handlers, "_make_xunfei_rtasr_session", make_unknown):
        response = await call({"vendor": "xunfei", "mode": "stream",
                               "services": ["xf_rtasr_llm"]})
        body = await body_of(response)
    item = body["results"]["xf_rtasr_llm"]
    check(failures, "未分类错误不冒充未开通",
          item["status"] == "连接失败" and item["allowed"] is True and item["kind"] == "unknown",
          str(item))
    check(failures, "未分类错误也清理",
          sessions[0].stopped == 1 and sessions[0].joined == 1, str(item))


async def test_doubao_handshake_and_cleanup(failures: list) -> None:
    sessions = []

    def make(keys, timeout):
        session = FakeSession()
        sessions.append(session)
        return session

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(handlers, "_make_doubao_stream_session", make):
        response = await call({"vendor": "doubao", "mode": "stream",
                               "services": ["db_stream"]})
        body = await body_of(response)
    item = body["results"]["db_stream"]
    check(failures, "豆包已开通", item["status"] == "已开通" and item["allowed"] is True,
          str(item))
    check(failures, "豆包 stop/join", sessions[0].stopped == 1 and sessions[0].joined == 1,
          str(item))

    sessions.clear()

    def make_error(keys, timeout):
        session = FakeSession(RuntimeError("豆包握手收到 401 帧：invalid api key"))
        sessions.append(session)
        return session

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(handlers, "_make_doubao_stream_session", make_error):
        response = await call({"vendor": "doubao", "mode": "stream",
                               "services": ["db_stream"]})
        body = await body_of(response)
    item = body["results"]["db_stream"]
    check(failures, "豆包密钥错误", item["status"] == "密钥错误" and item["allowed"] is False,
          str(item))
    check(failures, "豆包错误后 stop/join",
          sessions[0].stopped == 1 and sessions[0].joined == 1, str(item))


async def test_segment_calls_use_short_silence(failures: list) -> None:
    calls = []

    def fake_run(service, keys, pcm):
        calls.append((service, keys, bytes(pcm)))
        return ""

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_upload, "_run_service", fake_run):
        response = await call({"vendor": "xunfei", "mode": "stream",
                               "services": ["xf_iat_classic"]})
        body = await body_of(response)

    item = body["results"]["xf_iat_classic"]
    check(failures, "经典 IAT 已开通", item["status"] == "已开通" and item["allowed"] is True,
          str(item))
    check(failures, "经典 IAT 调用一次", len(calls) == 1 and calls[0][0] == "xf_iat_classic",
          str(calls))
    pcm = calls[0][2] if calls else b""
    check(failures, "经典 IAT 极短静音", 0 < len(pcm) <= 16000 and not any(pcm),
          f"{len(pcm)} 字节")

    calls.clear()
    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_upload, "_run_service", fake_run):
        response = await call({"vendor": "doubao", "mode": "file"})
        body = await body_of(response)
    check(failures, "文件模式默认链", list(body["results"] or {}) == ["db_file"],
          str(list(body.get("results") or {})))
    check(failures, "文件服务已开通", body["results"]["db_file"]["status"] == "已开通",
          str(body["results"]["db_file"]))
    check(failures, "文件服务极短静音", calls and 0 < len(calls[0][2]) <= 16000
          and not any(calls[0][2]), str(calls))

    def fake_error(service, keys, pcm):
        raise RuntimeError("腾讯录音文件识别失败：4003 UserNotRegistered")

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_upload, "_run_service", fake_error):
        response = await call({"vendor": "tencent", "mode": "file",
                               "services": ["tx_file_generic"]})
        body = await body_of(response)
    item = body["results"]["tx_file_generic"]
    check(failures, "腾讯文件未开通", item["status"] == "未开通" and item["allowed"] is False,
          str(item))

    def fake_db_silence(service, keys, pcm):
        raise TimeoutError("豆包识别等结果超时（音频 0.2s，submit 20000000，"
                           "最后 query 20000000，req abcdef12）")

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_upload, "_run_service", fake_db_silence):
        response = await call({"vendor": "doubao", "mode": "file",
                               "services": ["db_file"]})
        body = await body_of(response)
    item = body["results"]["db_file"]
    check(failures, "豆包文件静音但提交成功", item["status"] == "已开通"
          and item["allowed"] is True and item["kind"] == "granted", str(item))
    check(failures, "豆包文件成功消息不带密钥", "20000000" in item["message"], str(item))


async def test_tencent_file_does_not_require_app_id(failures: list) -> None:
    calls = []

    def fake_run(service, keys, pcm):
        calls.append((service, dict(keys)))
        return ""

    keys = {"app_id": "", "secret_id": "secret-id", "secret_key": "secret-key"}
    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(keys)), \
            mock.patch.object(asr_upload, "_run_service", fake_run):
        response = await call({"vendor": "tencent", "mode": "file",
                               "services": ["tx_file_generic"]})
        body = await body_of(response)
    item = body["results"]["tx_file_generic"]
    check(failures, "腾讯文件不要求 AppID", item["status"] == "已开通", str(item))
    check(failures, "腾讯文件真实调用", calls and calls[0][0] == "tx_file_generic", str(calls))


async def test_timeout_is_bounded_and_cleans_up(failures: list) -> None:
    sessions = []
    ticks = {"value": 0}
    original_timeout = handlers.PROBE_TIMEOUT_SECONDS

    def make(keys, timeout):
        session = FakeSession(delay=0.4)
        sessions.append(session)
        return session

    async def ticker():
        while True:
            await asyncio.sleep(0.02)
            ticks["value"] += 1

    task = asyncio.create_task(ticker())
    started = time.perf_counter()
    try:
        with mock.patch.object(handlers, "PROBE_TIMEOUT_SECONDS", 0.1), \
                mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
                mock.patch.object(handlers, "_make_xunfei_rtasr_session", make):
            response = await call({"vendor": "xunfei", "mode": "stream",
                                   "services": ["xf_rtasr_llm"]})
            body = await body_of(response)
    finally:
        task.cancel()
        handlers.PROBE_TIMEOUT_SECONDS = original_timeout
    elapsed = time.perf_counter() - started
    item = body["results"]["xf_rtasr_llm"]
    check(failures, "超时有界返回", elapsed < 0.4, f"{elapsed:.3f}s")
    check(failures, "超时状态", item["status"] == "连接失败" and item["allowed"] is True,
          str(item))
    check(failures, "超时事件循环没被堵", ticks["value"] >= 2, str(ticks["value"]))
    await asyncio.sleep(0.5)
    check(failures, "超时后仍 stop", sessions and sessions[0].stopped == 1, str(sessions))
    check(failures, "超时后仍 join", sessions and sessions[0].joined == 1, str(sessions))


async def test_concurrent_probes(failures: list) -> None:
    lock = threading.Lock()
    state = {"active": 0, "max": 0}

    def fake_probe(app_id, secret_id, secret_key, engine):
        with lock:
            state["active"] += 1
            state["max"] = max(state["max"], state["active"])
        try:
            time.sleep(0.2)
            return True, ""
        finally:
            with lock:
                state["active"] -= 1

    started = time.perf_counter()
    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_tencent_stream, "engine_probe", fake_probe):
        response = await call({"vendor": "tencent", "mode": "stream"})
        body = await body_of(response)
    elapsed = time.perf_counter() - started
    check(failures, "并发探测", state["max"] >= 2, str(state))
    check(failures, "并发耗时", elapsed < 0.75, f"{elapsed:.3f}s")
    check(failures, "并发全部成功", all(item["allowed"] for item in body["results"].values()),
          str(body))


async def test_auto_returns_no_fake_services(failures: list) -> None:
    def forbidden(*_args, **_kwargs):
        raise AssertionError("auto 不允许读密钥或发起探测")

    with mock.patch.object(asr_upload, "_asr_keys", forbidden), \
            mock.patch.object(asr_tencent_stream, "engine_probe", forbidden), \
            mock.patch.object(asr_upload, "_run_service", forbidden):
        for vendor in ("auto", "", None):
            response = await call({"vendor": vendor, "mode": "stream",
                                   "services": ["tx_stream_2"]})
            body = await body_of(response)
            check(failures, f"auto={vendor!r} ok", body.get("ok") is True, str(body))
            check(failures, f"auto={vendor!r} results", body.get("results") == {}, str(body))
            check(failures, f"auto={vendor!r} authorization",
                  body.get("authorization") == {}, str(body))


async def test_invalid_input(failures: list) -> None:
    response = await call({"vendor": "not-a-vendor", "mode": "stream"})
    body = await body_of(response)
    check(failures, "未知厂商 ok=false", body.get("ok") is False, str(body))
    check(failures, "未知厂商 400", response.status == 400, str(response.status))
    check(failures, "未知厂商空结果", body.get("results") == {}
          and body.get("authorization") == {}, str(body))
    response = await call({"vendor": "tencent", "mode": "nope"})
    body = await body_of(response)
    check(failures, "非法模式 ok=false", body.get("ok") is False, str(body))
    check(failures, "非法模式 400", response.status == 400, str(response.status))
    response = await call(["not", "a", "dict"])
    body = await body_of(response)
    check(failures, "非对象请求体", body.get("ok") is True and body.get("results") == {},
          str(body))
    with mock.patch.object(asr_upload, "_asr_keys",
                           lambda vendor: dict(GOOD_KEYS[vendor])):
        response = await call({"vendor": "xunfei", "mode": "stream",
                               "services": ["tx_stream_2", "not-a-service"]})
        body = await body_of(response)
    for service in ("tx_stream_2", "not-a-service"):
        check(failures, f"跨厂商/未知服务 {service}", body["results"][service]["status"] == "未接入"
              and body["results"][service]["allowed"] is False, str(body["results"][service]))


async def test_redaction(failures: list) -> None:
    secret_id = "SECRETID123"
    secret_key = "SECRETKEY456"
    signed = ("wss://asr.cloud.tencent.com/asr/v2/app?secretid=" + secret_id
              + "&signature=abcdef&token=" + secret_key)

    def fake_probe(app_id, secret_id_arg, secret_key_arg, engine):
        raise RuntimeError(f"4002 AuthFailure secretid={secret_id} secretkey={secret_key} url={signed}")

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_tencent_stream, "engine_probe", fake_probe):
        response = await call({"vendor": "tencent", "mode": "stream",
                               "services": ["tx_stream_2"]})
        body = await body_of(response)
    raw = json.dumps(body, ensure_ascii=False)
    item = body["results"]["tx_stream_2"]
    check(failures, "脱敏状态", item["status"] == "密钥错误", str(item))
    for secret in (secret_id, secret_key, "signature=abcdef", "wss://", "https://"):
        check(failures, f"脱敏不含 {secret}", secret not in raw, raw)


def test_route_registered(failures: list) -> None:
    with open(os.path.join(ROOT, "hub.py"), encoding="utf-8") as handle:
        source = handle.read()
    check(failures, "hub 导入探测入口", "handle_asr_probe" in source, "hub.py 没有导入")
    check(failures, "hub 注册 /asr/probe",
          'web.post("/asr/probe", handle_asr_probe)' in source, "hub.py 没有路由")


async def test_services_deduplicated(failures: list) -> None:
    def fake_probe(app_id, secret_id, secret_key, engine):
        return True, ""

    with mock.patch.object(asr_upload, "_asr_keys", lambda vendor: dict(GOOD_KEYS[vendor])), \
            mock.patch.object(asr_tencent_stream, "engine_probe", fake_probe):
        response = await call({"vendor": "tencent", "mode": "stream",
                               "services": ["tx_stream_2", "tx_stream_2", "tx_stream_1"]})
        body = await body_of(response)
    check(failures, "服务去重且保序",
          list(body["results"]) == ["tx_stream_2", "tx_stream_1"], str(list(body["results"])))

    def forbidden(*_args, **_kwargs):
        raise AssertionError("显式空 services 不允许读密钥或发起探测")

    with mock.patch.object(asr_upload, "_asr_keys", forbidden):
        response = await call({"vendor": "tencent", "mode": "stream", "services": []})
        body = await body_of(response)
    check(failures, "显式空 services 不猜服务",
          body.get("results") == {} and body.get("authorization") == {}, str(body))


async def main_async(failures: list) -> None:
    for test in (test_default_chain_and_success,
                 test_wired_segment_and_missing_keys,
                 test_tencent_status_mapping,
                 test_tencent_network_and_protocol,
                 test_tencent_engine_probe_fake_ws,
                 test_xunfei_rtasr_handshake_and_cleanup,
                 test_doubao_handshake_and_cleanup,
                 test_segment_calls_use_short_silence,
                 test_tencent_file_does_not_require_app_id,
                 test_timeout_is_bounded_and_cleans_up,
                 test_concurrent_probes,
                 test_auto_returns_no_fake_services,
                 test_invalid_input,
                 test_redaction,
                 test_services_deduplicated):
        try:
            await test(failures)
        except Exception as error:  # noqa: BLE001 - 测试自己要把异常收成失败项
            failures.append(f"{test.__name__} 抛异常：{type(error).__name__}: {error}")
    test_route_registered(failures)


def main() -> int:
    failures: list = []
    asyncio.run(main_async(failures))
    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"ASR 探测测试：{len(failures)} 项失败")
        return 1
    print("ASR 探测测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
