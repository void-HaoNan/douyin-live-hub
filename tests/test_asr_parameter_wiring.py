"""M5 参数接线：能力矩阵、真实工厂、/asr/state 运行态和授权语义。

这条测试只碰纯函数 / 假会话，不联网、不读真实密钥、不改真实配置：
1. 能力矩阵的断句参数必须和麦克风/电脑声音工厂实际传下去的一致；
2. 腾讯 auto 降级后，会话对象上记录真实 engine 和真实 service；
3. 讯飞只有 auto / xf_rtasr_llm 进持续流式，经典 IAT 明确回落到整段；
4. /asr/state 暴露 stream_service / stream_engine / stream_partials /
   stream_last_error，桌面补 ready/active/name/service/engine/finals/reason/
   last_error/last_final_at，并区分配置与实际；
5. authorization 按 service 的最近证据：真实终句/成功 last_route 才标已授权，
   真实错误用 asr_matrix.error_kind 输出分类文案，密钥存在/建连本身不算授权。

跑法：
    python -X utf8 tests/test_asr_parameter_wiring.py
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import asr_upload
import desktop_listen
import hub_handlers_controls as handlers
import mic_listen
from lib import asr_matrix, settings, stt_creds


class FakeSession:
    def __init__(self) -> None:
        self.start_calls = 0
        self.stopped = False

    def start(self, timeout: float = 10.0) -> None:
        self.start_calls += 1

    def feed(self, _pcm: bytes) -> None:
        pass

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float = 1.0) -> None:
        return None

    def is_closed(self) -> bool:
        return self.stopped


def check(failures: list[str], title: str, condition: bool, detail="") -> None:
    if not condition:
        failures.append(f"{title}：{detail}")


def install_module(name: str, module: types.ModuleType):
    previous = sys.modules.get(name)
    sys.modules[name] = module
    return previous


def restore_module(name: str, previous) -> None:
    if previous is None:
        sys.modules.pop(name, None)
    else:
        sys.modules[name] = previous


def reset_mic_state() -> None:
    mic_listen.STREAM_STATE.update({
        "enabled": False, "name": "", "reason": "", "session": None,
        "active": False, "finals": 0, "partials": 0, "last_final_at": 0.0,
        "fallbacks": 0, "sent_bytes": 0, "service": "", "engine": "",
        "last_error": "", "error_hint": "",
    })


def reset_desktop_state() -> None:
    if not hasattr(desktop_listen, "STREAM_STATE"):
        return
    desktop_listen.STREAM_STATE.update({
        "ready": False, "active": False, "name": "", "service": "",
        "engine": "", "finals": 0, "partials": 0, "reason": "",
        "last_error": "", "last_error_hint": "", "last_final_at": 0.0,
        "provider": "",
    })


def factory_open(module_name: str, session: FakeSession, engine: str = ""):
    """装一个假的厂商模块，返回 (module, captured)。"""
    captured: dict = {}
    module = types.ModuleType(module_name)

    def fake_open(*args, **kwargs):
        captured.update({"args": args, "kwargs": dict(kwargs)})
        return (session, engine) if module_name == "asr_tencent_stream" else session

    module.open_stream = fake_open
    if module_name == "asr_tencent_stream":
        module.ENGINE = engine or "16k_zh_en_2.0"
    previous = install_module(module_name, module)
    return module, captured, previous


def case_matrix_parameters(failures: list[str]) -> None:
    rows = {row["service"]: row for row in asr_matrix.rows()}
    rtasr = rows["xf_rtasr_llm"]
    check(failures, "讯飞 RTASR 支持持续 PCM",
          rtasr["continuous"] is True and rtasr["transport"] == "stream", rtasr)
    check(failures, "讯飞 RTASR 需要三项密钥",
          tuple(rtasr["keys"]) == ("APPID", "APIKey", "APISecret"), rtasr["keys"])
    classic = rows["xf_iat_classic"]
    check(failures, "经典听写只能是整段 WebSocket",
          classic["continuous"] is False and classic["transport"] == "ws_once", classic)
    check(failures, "经典听写服务端 eos 2000ms",
          classic["endpoint"] == "eos" and classic["endpoint_effective_ms"] == 2000,
          classic)
    doubao = rows["db_stream"]
    check(failures, "豆包断句参数是 end_window_size=800",
          doubao["endpoint"] == "end_window_size"
          and doubao["endpoint_effective_ms"] == 800, doubao)
    for service in ("tx_stream_2", "tx_stream_1", "tx_stream_generic"):
        row = rows[service]
        # 协议默认是 1000/30000，麦克风与电脑声音实际都传 600/8000；
        # 两个数都要保留，不能用 effective 抹掉 default。
        check(failures, f"{service} 协议默认 1000ms",
              row["endpoint"] == "vad_silence_time"
              and row["endpoint_default_ms"] == 1000, row)
        check(failures, f"{service} 实际静音断句 600ms",
              row["endpoint_effective_ms"] == 600, row)
        check(failures, f"{service} 协议默认最长 30000ms",
              row["max_sentence"] == "max_speak_time"
              and row["max_sentence_default_ms"] == 30000, row)
        check(failures, f"{service} 实际最长一句 8000ms",
              row["max_sentence_effective_ms"] == 8000, row)


def case_mic_factory(failures: list[str]) -> None:
    mic_settings = {
        "voice.asr_mode": "stream", "voice.asr_vendor": "xunfei",
        "voice.asr_service": "auto",
    }
    creds = {"xunfei_app_id": "app", "xunfei_api_key": "key",
             "xunfei_api_secret": "secret"}
    session = FakeSession()
    _module, captured, previous = factory_open("asr_xunfei_stream", session)
    try:
        with mock.patch.object(settings, "get",
                               side_effect=lambda key, default=None: mic_settings.get(key, default)), \
                mock.patch.object(stt_creds, "get",
                                  side_effect=lambda key, default="": creds.get(key, default)):
            name, make, _note = mic_listen.stream_available()
            check(failures, "麦克风讯飞 auto 能建持续会话",
                  callable(make) and "讯飞" in name, (name, _note))
            if callable(make):
                made = make(on_final=lambda _text: None,
                            on_partial=lambda _text: None,
                            on_error=lambda _error: None,
                            log=lambda _msg: None, tag="测试")
                check(failures, "麦克风讯飞 auto 实际服务 xf_rtasr_llm",
                      captured.get("args", ("",))[0] == "xf_rtasr_llm",
                      captured.get("args", ("",))[0])
                check(failures, "麦克风讯飞三项凭据按位传入",
                      tuple(captured.get("args", ())[1:4]) == ("app", "key", "secret"),
                      "args 数量不对")
                blocked = {"end_window_size", "vad_silence_ms", "max_speak_ms", "engines"}
                check(failures, "麦克风讯飞没有夹带豆包/腾讯参数",
                      not (blocked & set(captured.get("kwargs") or {})),
                      captured.get("kwargs"))
                check(failures, "麦克风工厂不替调用方 start",
                      made.start_calls == 0, made.start_calls)
                check(failures, "麦克风讯飞会话记录实际服务，engine 保持空",
                      getattr(made, "service", "") == "xf_rtasr_llm"
                      and getattr(made, "engine", "") == "",
                      (getattr(made, "service", ""), getattr(made, "engine", "")))

            mic_settings["voice.asr_service"] = "xf_rtasr_llm"
            _name, make, note = mic_listen.stream_available()
            check(failures, "麦克风明确 xf_rtasr_llm 能建持续会话",
                  callable(make), note)

            mic_settings["voice.asr_service"] = "xf_iat_classic"
            _name, make, note = mic_listen.stream_available()
            check(failures, "麦克风经典 IAT 明确回退整段",
                  make is None and "整段" in note and "经典" in note, note)
    finally:
        restore_module("asr_xunfei_stream", previous)

    # 腾讯 auto：不钉死引擎，实际 engine 通过会话对象带出来。
    mic_settings.update({"voice.asr_vendor": "tencent", "voice.asr_service": "auto"})
    tx_session = FakeSession()
    _module, captured, previous = factory_open("asr_tencent_stream", tx_session, "16k_zh")
    try:
        with mock.patch.object(settings, "get",
                               side_effect=lambda key, default=None: mic_settings.get(key, default)), \
                mock.patch.object(stt_creds, "tencent_triple",
                                  return_value=("app", "sid", "skey")):
            _name, make, _note = mic_listen.stream_available()
            made = make(on_final=lambda _text: None)
            kwargs = captured.get("kwargs") or {}
            cap = asr_matrix.capability("tx_stream_generic")
            check(failures, "麦克风腾讯保留 600/8000",
                  kwargs.get("vad_silence_ms") == 600
                  and kwargs.get("max_speak_ms") == 8000, kwargs)
            check(failures, "麦克风腾讯参数与矩阵 effective 一致",
                  kwargs.get("vad_silence_ms") == cap["endpoint_effective_ms"]
                  and kwargs.get("max_speak_ms") == cap["max_sentence_effective_ms"],
                  (kwargs, cap))
            check(failures, "麦克风腾讯 auto 不钉死引擎",
                  "engines" not in kwargs, kwargs.get("engines"))
            check(failures, "麦克风腾讯 auto 记录真实降级服务",
                  getattr(made, "service", "") == "tx_stream_generic"
                  and getattr(made, "engine", "") == "16k_zh",
                  (getattr(made, "service", ""), getattr(made, "engine", "")))
            check(failures, "麦克风腾讯工厂不 start",
                  made.start_calls == 0, made.start_calls)

            mic_settings["voice.asr_service"] = "tx_stream_2"
            _name, make, _note = mic_listen.stream_available()
            make(on_final=lambda _text: None)
            check(failures, "麦克风腾讯明确服务只钉一个引擎",
                  (captured.get("kwargs") or {}).get("engines") == ("16k_zh_en_2.0",),
                  captured.get("kwargs"))
    finally:
        restore_module("asr_tencent_stream", previous)


def case_desktop_factory(failures: list[str]) -> None:
    desktop_settings = {
        "desktop.asr_vendor": "xunfei", "desktop.asr_service": "auto",
        "desktop.stt_vad_silence": 600, "desktop.stt_max_speak": 8000,
        "desktop.stt_end_window": 800,
    }
    creds = {"xunfei_app_id": "app", "xunfei_api_key": "key",
             "xunfei_api_secret": "secret"}
    session = FakeSession()
    _module, captured, previous = factory_open("asr_xunfei_stream", session)
    try:
        with mock.patch.object(settings, "get",
                               side_effect=lambda key, default=None: desktop_settings.get(key, default)), \
                mock.patch.object(stt_creds, "get",
                                  side_effect=lambda key, default="": creds.get(key, default)):
            name, make, _note = desktop_listen._stream_factory()
            check(failures, "电脑声音讯飞 auto 能建持续会话",
                  callable(make) and "讯飞" in name, (name, _note))
            if callable(make):
                made = make(on_final=lambda _text: None,
                            on_partial=lambda _text: None,
                            on_error=lambda _error: None,
                            log=lambda _msg: None, tag="电脑声音")
                blocked = {"end_window_size", "vad_silence_ms", "max_speak_ms", "engines"}
                check(failures, "电脑声音讯飞没有夹带豆包/腾讯参数",
                      not (blocked & set(captured.get("kwargs") or {})),
                      captured.get("kwargs"))
                check(failures, "电脑声音工厂不替调用方 start",
                      made.start_calls == 0, made.start_calls)
                check(failures, "电脑声音讯飞会话记录实际服务，engine 保持空",
                      getattr(made, "service", "") == "xf_rtasr_llm"
                      and getattr(made, "engine", "") == "",
                      (getattr(made, "service", ""), getattr(made, "engine", "")))

            desktop_settings["desktop.asr_service"] = "xf_rtasr_llm"
            _name, make, note = desktop_listen._stream_factory()
            check(failures, "电脑声音明确 xf_rtasr_llm 能建持续会话",
                  callable(make), note)

            desktop_settings["desktop.asr_service"] = "xf_iat_classic"
            _name, make, note = desktop_listen._stream_factory()
            check(failures, "电脑声音经典 IAT 明确停用并说明整段",
                  make is None and "整段" in note, note)
    finally:
        restore_module("asr_xunfei_stream", previous)

    desktop_settings.update({"desktop.asr_vendor": "tencent",
                             "desktop.asr_service": "auto"})
    tx_session = FakeSession()
    _module, captured, previous = factory_open("asr_tencent_stream", tx_session, "16k_zh")
    try:
        with mock.patch.object(settings, "get",
                               side_effect=lambda key, default=None: desktop_settings.get(key, default)), \
                mock.patch.object(stt_creds, "tencent_triple",
                                  return_value=("app", "sid", "skey")):
            _name, make, _note = desktop_listen._stream_factory()
            made = make(on_final=lambda _text: None)
            kwargs = captured.get("kwargs") or {}
            cap = asr_matrix.capability("tx_stream_generic")
            check(failures, "电脑声音腾讯保留 600/8000",
                  kwargs.get("vad_silence_ms") == 600
                  and kwargs.get("max_speak_ms") == 8000, kwargs)
            check(failures, "电脑声音腾讯参数与矩阵 effective 一致",
                  kwargs.get("vad_silence_ms") == cap["endpoint_effective_ms"]
                  and kwargs.get("max_speak_ms") == cap["max_sentence_effective_ms"],
                  (kwargs, cap))
            check(failures, "电脑声音腾讯 auto 记录真实降级服务",
                  getattr(made, "service", "") == "tx_stream_generic"
                  and getattr(made, "engine", "") == "16k_zh",
                  (getattr(made, "service", ""), getattr(made, "engine", "")))
    finally:
        restore_module("asr_tencent_stream", previous)

    desktop_settings.update({"desktop.asr_vendor": "doubao"})
    fake_db = types.ModuleType("asr_doubao_stream")

    class FakeDoubao(FakeSession):
        def __init__(self, key, **kwargs):
            super().__init__()
            self.key = key
            self.kwargs = dict(kwargs)

    fake_db.StreamRecognizer = FakeDoubao
    previous = install_module("asr_doubao_stream", fake_db)
    try:
        with mock.patch.object(settings, "get",
                               side_effect=lambda key, default=None: desktop_settings.get(key, default)), \
                mock.patch.object(stt_creds, "doubao_key", return_value="test-key"):
            _name, make, _note = desktop_listen._stream_factory()
            made = make(on_final=lambda _text: None)
            cap = asr_matrix.capability("db_stream")
            check(failures, "电脑声音豆包仍传 end_window_size=800",
                  made.kwargs.get("end_window_size") == 800, made.kwargs)
            check(failures, "电脑声音豆包参数与矩阵 effective 一致",
                  made.kwargs.get("end_window_size") == cap["endpoint_effective_ms"],
                  (made.kwargs, cap))
            check(failures, "电脑声音豆包记录实际服务 db_stream",
                  getattr(made, "service", "") == "db_stream",
                  getattr(made, "service", ""))
    finally:
        restore_module("asr_doubao_stream", previous)


def case_state_contract(failures: list[str]) -> None:
    reset_mic_state()
    reset_desktop_state()
    # 用假设置/假密钥跑自检，绝不读真实插件配置或密钥。
    fake_settings = {"voice.asr_mode": "stream", "voice.asr_vendor": "xunfei",
                     "voice.asr_service": "xf_iat_classic"}
    fake_creds = {"xunfei_app_id": "app", "xunfei_api_key": "key",
                  "xunfei_api_secret": "secret"}
    with mock.patch.object(settings, "get",
                           side_effect=lambda key, default=None:
                           fake_settings.get(key, default)), \
            mock.patch.object(stt_creds, "get",
                              side_effect=lambda key, default="":
                              fake_creds.get(key, default)):
        mic_state = mic_listen.runtime_state()
    for key in ("stream_service", "stream_engine", "stream_partials",
                "stream_last_error", "stream_finals", "stream_active",
                "stream_ready", "stream_available", "stream_name", "stream_reason"):
        check(failures, f"/asr/state 缺 {key}", key in mic_state, sorted(mic_state))
    check(failures, "麦克风没有活跃会话时 stream_ready 不能为真",
          mic_state.get("stream_ready") is False, mic_state.get("stream_ready"))

    desktop_state = (desktop_listen.runtime_state()
                     if hasattr(desktop_listen, "runtime_state") else {})
    for key in ("ready", "active", "name", "service", "engine", "finals",
                "partials", "reason", "last_error", "last_final_at"):
        check(failures, f"桌面运行态缺 {key}", key in desktop_state, sorted(desktop_state))
    check(failures, "桌面默认 ready/active 为假",
          desktop_state.get("ready") is False and desktop_state.get("active") is False,
          desktop_state)


async def _body_of(response) -> dict:
    raw = response.text
    if callable(raw):
        raw = await raw()
    return json.loads(raw)


def call_asr_state(state: dict, desktop_state: dict, settings_values: dict,
                   last_route: dict | None = None) -> dict:
    async def run() -> dict:
        with mock.patch.object(handlers.mic_listen, "runtime_state",
                               lambda: dict(state), create=True), \
                mock.patch.object(handlers.desktop_listen, "runtime_state",
                                  lambda: dict(desktop_state), create=True), \
                mock.patch.object(settings, "get",
                                  side_effect=lambda key, default=None:
                                  settings_values.get(key, default)), \
                mock.patch.object(asr_upload, "LAST_ROUTE",
                                  dict(last_route or {})):
            response = await handlers.handle_asr_state(None)
            return await _body_of(response)

    return asyncio.run(run())


def base_state(**overrides) -> dict:
    state = {
        "ok": True, "stream_requested": True, "stream_ready": False,
        "stream_active": False, "stream_service": "", "stream_engine": "",
        "stream_finals": 0, "stream_partials": 0, "stream_last_error": "",
        "stream_last_error_hint": "", "stream_final_at": 0.0,
        "stream_last_error_at": 0.0, "stream_final_by_service": {},
        "stream_error_by_service": {},
        "asr": {"mode": "stream", "vendor": "xunfei", "service": "auto", "chain": []},
    }
    state.update(overrides)
    return state


def base_desktop(**overrides) -> dict:
    state = {
        "ready": True, "active": False, "name": "豆包", "service": "",
        "engine": "", "finals": 0, "partials": 0, "reason": "",
        "last_error": "", "last_error_hint": "", "last_final_at": 0.0,
        "last_error_at": 0.0, "last_error_kind": "", "last_error_service": "",
        "finals_by_service": {}, "errors_by_service": {},
        "provider": "doubao",
    }
    state.update(overrides)
    return state


BASE_SETTINGS = {
    "voice.asr_mode": "stream", "voice.asr_vendor": "xunfei",
    "voice.asr_service": "auto", "desktop.asr_vendor": "doubao",
    "desktop.asr_service": "auto", "desktop.stt_vad_silence": 600,
    "desktop.stt_max_speak": 8000, "desktop.stt_end_window": 800,
}


def case_asr_state_authorization(failures: list[str]) -> None:
    # 1) 默认：有配置、有密钥、能建工厂，但没有真实终句 / 真实错误 → 未检测。
    body = call_asr_state(base_state(), base_desktop(), BASE_SETTINGS)
    check(failures, "默认 authorization 为空（全部未检测）",
          body.get("authorization") == {}, body.get("authorization"))
    rows = {row["service"]: row for row in asr_matrix.runtime_rows(body)}
    check(failures, "runtime_rows 默认全部未检测",
          all(row["authorization"] == asr_matrix.AUTHORIZATION_UNDETECTED
              for row in rows.values()),
          {key: row["authorization"] for key, row in rows.items()
           if row["authorization"] != asr_matrix.AUTHORIZATION_UNDETECTED})

    # 2) 建连成功但没有终句 → 仍然不是授权证据。
    body = call_asr_state(
        base_state(stream_ready=True, stream_active=True,
                   stream_service="xf_rtasr_llm", stream_engine="",
                   stream_partials=5,
                   asr={"mode": "stream", "vendor": "xunfei",
                        "service": "xf_rtasr_llm", "chain": ["xf_rtasr_llm"]}),
        base_desktop(), BASE_SETTINGS)
    check(failures, "建连/中间结果不等于账号授权",
          body.get("authorization") == {}, body.get("authorization"))

    # 3) 真实终句 → 已授权。
    body = call_asr_state(
        base_state(stream_ready=True, stream_active=True,
                   stream_service="xf_rtasr_llm", stream_engine="",
                   stream_finals=1, stream_partials=4,
                   stream_final_at=1700000000.0,
                   stream_final_by_service={"xf_rtasr_llm": {
                       "last_final_at": 1700000000.0}},
                   asr={"mode": "stream", "vendor": "xunfei",
                        "service": "xf_rtasr_llm", "chain": ["xf_rtasr_llm"]}),
        base_desktop(), BASE_SETTINGS)
    check(failures, "真实终句才标已授权",
          (body.get("authorization") or {}).get("xf_rtasr_llm")
          == asr_matrix.AUTHORIZATION_GRANTED, body.get("authorization"))
    rows = {row["service"]: row for row in asr_matrix.runtime_rows(body)}
    check(failures, "runtime_rows 读取 authorization 的已授权",
          rows["xf_rtasr_llm"]["authorization"]
          == asr_matrix.AUTHORIZATION_GRANTED,
          rows["xf_rtasr_llm"]["authorization"])
    check(failures, "runtime_rows 读取 stream_active",
          rows["xf_rtasr_llm"]["runtime"]["stream_active"] is True,
          rows["xf_rtasr_llm"]["runtime"])
    check(failures, "/asr/state 暴露 stream 运行字段",
          body.get("stream_service") == "xf_rtasr_llm"
          and body.get("stream_engine") == ""
          and body.get("stream_partials") == 4
          and body.get("stream_last_error") == "",
          {key: body.get(key) for key in
           ("stream_service", "stream_engine", "stream_partials", "stream_last_error")})

    # 3b) 配置是 auto，但真实会话选择了 xf_rtasr_llm：runtime_rows 必须按
    # stream_service/stream_engine 标出真实服务，不能因为 auto 就不猜。
    body = call_asr_state(
        base_state(stream_ready=True, stream_active=True,
                   stream_service="xf_rtasr_llm", stream_engine="",
                   stream_finals=1,
                   stream_final_at=1700000000.0,
                   stream_final_by_service={"xf_rtasr_llm": {
                       "last_final_at": 1700000000.0}},
                   asr={"mode": "stream", "vendor": "xunfei",
                        "service": "auto", "chain": ["xf_rtasr_llm"]}),
        base_desktop(), BASE_SETTINGS)
    rows = {row["service"]: row for row in asr_matrix.runtime_rows(body)}
    check(failures, "auto 配置下 runtime_rows 读取真实 stream_service",
          rows["xf_rtasr_llm"]["runtime"]["stream_active"] is True
          and rows["xf_rtasr_llm"]["runtime"]["stream_engine"] == "",
          rows["xf_rtasr_llm"]["runtime"])

    # 4) 真实错误按厂商解释分类：11201 未授权。
    body = call_asr_state(
        base_state(stream_service="xf_rtasr_llm", stream_engine="",
                   stream_last_error="11201 licc failed",
                   stream_last_error_at=1700000001.0,
                   stream_error_by_service={"xf_rtasr_llm": {
                       "last_error_at": 1700000001.0,
                       "last_error": "11201 licc failed",
                       "error_kind": "unauthorized"}},
                   asr={"mode": "stream", "vendor": "xunfei",
                        "service": "xf_rtasr_llm", "chain": ["xf_rtasr_llm"]}),
        base_desktop(), BASE_SETTINGS)
    check(failures, "讯飞 11201 标未授权",
          (body.get("authorization") or {}).get("xf_rtasr_llm")
          == asr_matrix.AUTHORIZATION_DENIED, body.get("authorization"))
    check(failures, "真实错误带出 explain 分类",
          "未授权" in str(body.get("stream_last_error_hint") or ""),
          body.get("stream_last_error_hint"))
    rows = {row["service"]: row for row in asr_matrix.runtime_rows(body)}
    check(failures, "runtime_rows 读取 authorization 的未授权",
          rows["xf_rtasr_llm"]["authorization"]
          == asr_matrix.AUTHORIZATION_DENIED,
          rows["xf_rtasr_llm"]["authorization"])

    # 5) 限流不是未授权，也不能把原文丢掉。
    body = call_asr_state(
        base_state(stream_service="db_stream", stream_engine="",
                   stream_last_error="429 too many requests",
                   stream_last_error_at=1700000001.0,
                   stream_error_by_service={"db_stream": {
                       "last_error_at": 1700000001.0,
                       "last_error": "429 too many requests",
                       "error_kind": "quota"}},
                   asr={"mode": "stream", "vendor": "doubao",
                        "service": "db_stream", "chain": ["db_stream"]}),
        base_desktop(), dict(BASE_SETTINGS, **{"voice.asr_vendor": "doubao"}))
    check(failures, "限流输出额度/流控分类而不是未授权",
          (body.get("authorization") or {}).get("db_stream") == "额度不足",
          body.get("authorization"))
    check(failures, "限流仍保留 explain 分类",
          "流控" in str(body.get("stream_last_error_hint") or ""),
          body.get("stream_last_error_hint"))

    # 6) 桌面真实终句 → 已授权；桌面字段齐全且配置/实际分开。
    desktop = base_desktop(ready=True, active=True, name="腾讯云",
                           service="tx_stream_2", engine="16k_zh_en_2.0",
                           finals=2, partials=5, provider="tencent",
                           last_final_at=1700000000.0,
                           finals_by_service={"tx_stream_2": {
                               "last_final_at": 1700000000.0}})
    desktop_settings = dict(BASE_SETTINGS, **{"desktop.asr_vendor": "tencent"})
    body = call_asr_state(
        base_state(asr={"mode": "stream", "vendor": "xunfei",
                        "service": "auto", "chain": []}),
        desktop, desktop_settings)
    check(failures, "桌面真实终句标已授权",
          (body.get("authorization") or {}).get("tx_stream_2")
          == asr_matrix.AUTHORIZATION_GRANTED, body.get("authorization"))
    desktop_info = body.get("desktop") or {}
    for key in ("ready", "active", "name", "service", "engine", "finals",
                "reason", "last_error", "last_final_at"):
        check(failures, f"/asr/state desktop 缺 {key}", key in desktop_info,
              sorted(desktop_info))
    check(failures, "桌面服务字段是实际值，配置单独保留",
          desktop_info.get("service") == "tx_stream_2"
          and desktop_info.get("configured_service") == "auto",
          (desktop_info.get("service"), desktop_info.get("configured_service")))
    check(failures, "桌面 provider 仍是配置值",
          desktop_info.get("provider") == "tencent",
          desktop_info.get("provider"))
    rows = {row["service"]: row for row in asr_matrix.runtime_rows(body)}
    check(failures, "runtime_rows 读取桌面实际服务/引擎",
          rows["tx_stream_2"]["runtime"]["desktop_active"] is True
          and rows["tx_stream_2"]["runtime"]["desktop_engine"] == "16k_zh_en_2.0",
          rows["tx_stream_2"]["runtime"])

    # 7) last_route 已有成功 → 已授权（即便没有当前终句）。
    body = call_asr_state(
        base_state(), base_desktop(), BASE_SETTINGS,
        last_route={"vendor": "doubao", "mode": "stream",
                    "service": "db_stream", "engine": "", "at": 1700000000.5})
    check(failures, "last_route 成功可标已授权",
          (body.get("authorization") or {}).get("db_stream")
          == asr_matrix.AUTHORIZATION_GRANTED, body.get("authorization"))
    rows = {row["service"]: row for row in asr_matrix.runtime_rows(body)}
    check(failures, "runtime_rows 读取 last_route 的成功",
          rows["db_stream"]["runtime"]["last_used"] is True
          and rows["db_stream"]["authorization"]
          == asr_matrix.AUTHORIZATION_GRANTED,
          rows["db_stream"])


def main() -> int:
    failures: list[str] = []
    case_matrix_parameters(failures)
    case_mic_factory(failures)
    case_desktop_factory(failures)
    case_state_contract(failures)
    case_asr_state_authorization(failures)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("M5 参数接线测试通过：矩阵参数、真实工厂、运行态字段与授权语义一致")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
