"""麦克风流式识别的开关判定测试（离线）。

2026-11-15 接入流式后，`voice.asr_mode` 第一次真的决定走哪条路，
所以这条边界必须能验：选「录音文件转写」时绝不能建流式会话；
选「实时语音识别」时只有真正支持持续 PCM 的服务能建会话，
其余（讯飞经典听写等）必须明确回落整段并说明原因，不能伪造 stream_ready。

跑法：
    python -X utf8 tests/test_mic_stream_switch.py
"""
from __future__ import annotations

import os
import sys
import types

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

SETTINGS: dict = {}
XUNFEI_CALL: dict = {}
TENCENT_CALL: dict = {}


class FakeSession:
    """能记录 start 次数的未启动会话；工厂不能替调用方 start。"""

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


def _install_fake_lib() -> dict:
    """把 lib.settings / lib.stt_creds / lib.asr_matrix 换成内存假件。"""
    lib = types.ModuleType("lib")
    lib.__path__ = []  # 让 import 认它是个包
    settings = types.ModuleType("lib.settings")
    settings.get = lambda key, default=None: SETTINGS.get(key, default)
    creds = types.ModuleType("lib.stt_creds")
    creds.doubao_key = lambda: str(SETTINGS.get("__doubao_key") or "")
    creds.tencent_triple = lambda: tuple(SETTINGS.get("__tencent") or ("", "", ""))
    creds.get = lambda name, default="": str(
        (SETTINGS.get("__creds") or {}).get(name, default) or "")
    matrix = types.ModuleType("lib.asr_matrix")
    matrix.summary = lambda mode, vendor, service: f"{vendor}/{mode}/{service}"
    matrix.vendor_label = lambda vendor: str(vendor)
    matrix.explain = lambda message, vendor="": (
        "当前应用未授权或未开通这个服务" if "11201" in str(message)
        else ("请求太频繁触发流控" if "429" in str(message) else ""))
    upload = types.ModuleType("asr_upload")
    upload.validate = lambda: {"ok": True, "reason": ""}
    upload.provider_label = lambda: "测试提供商"
    upload.warmup_host = lambda: ""
    upload.ENGINE_BY_SERVICE = {"tx_stream_2": "16k_zh_en_2.0",
                                "tx_stream_1": "16k_zh_en",
                                "tx_stream_generic": "16k_zh"}
    lib.settings = settings
    lib.stt_creds = creds
    lib.asr_matrix = matrix
    saved = {name: sys.modules.get(name) for name in (
        "lib", "lib.settings", "lib.stt_creds", "lib.asr_matrix", "asr_upload")}
    sys.modules.update({"lib": lib, "lib.settings": settings,
                        "lib.stt_creds": creds, "lib.asr_matrix": matrix,
                        "asr_upload": upload})
    return saved


def _restore(saved: dict) -> None:
    for name, module in saved.items():
        if module is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = module


def _install_fake_xunfei(session: FakeSession) -> dict:
    module = types.ModuleType("asr_xunfei_stream")

    def fake_open(service, app_id="", api_key="", api_secret="", **kwargs):
        XUNFEI_CALL.clear()
        XUNFEI_CALL.update({"service": service, "app_id": app_id,
                            "api_key": api_key, "api_secret": api_secret,
                            "kwargs": dict(kwargs)})
        return session

    module.open_stream = fake_open
    previous = sys.modules.get("asr_xunfei_stream")
    sys.modules["asr_xunfei_stream"] = module
    return {"name": "asr_xunfei_stream", "previous": previous}


def _install_fake_tencent(session: FakeSession, engine: str) -> dict:
    module = types.ModuleType("asr_tencent_stream")

    def fake_open(app_id, secret_id, secret_key, **kwargs):
        TENCENT_CALL.clear()
        TENCENT_CALL.update({"app_id": app_id, "secret_id": secret_id,
                             "secret_key": secret_key, "kwargs": dict(kwargs)})
        return session, engine

    module.open_stream = fake_open
    previous = sys.modules.get("asr_tencent_stream")
    sys.modules["asr_tencent_stream"] = module
    return {"name": "asr_tencent_stream", "previous": previous}


def _restore_module(saved: dict) -> None:
    if saved["previous"] is None:
        sys.modules.pop(saved["name"], None)
    else:
        sys.modules[saved["name"]] = saved["previous"]


def _reset_stream_state(mic) -> None:
    mic.STREAM_STATE.update({
        "enabled": False, "name": "", "reason": "", "session": None,
        "active": False, "finals": 0, "partials": 0, "last_final_at": 0.0,
        "fallbacks": 0, "sent_bytes": 0, "service": "", "engine": "",
        "last_error": "", "error_hint": "", "last_error_at": 0.0,
        "last_error_kind": "", "last_error_service": "",
        "finals_by_service": {}, "errors_by_service": {},
    })


def main() -> int:
    saved = _install_fake_lib()
    failures: list[str] = []
    try:
        import mic_listen

        def check(title: str, mode: str, vendor: str, want_ok: bool,
                  want_text: str = "", service: str = "auto") -> None:
            SETTINGS.clear()
            SETTINGS.update({"voice.asr_mode": mode, "voice.asr_vendor": vendor,
                             "voice.asr_service": service})
            if want_ok and vendor == "doubao":
                SETTINGS["__doubao_key"] = "test-key-not-real"
            if want_ok and vendor == "tencent":
                SETTINGS["__tencent"] = ("app", "sid", "skey")
            name, make, note = mic_listen.stream_available()
            if want_ok:
                if not callable(make):
                    failures.append(f"{title}：应该能建流式，实际 {note!r}")
                elif want_text and want_text not in str(name):
                    failures.append(f"{title}：名字应是 {want_text}，实际 {name!r}")
            else:
                if make is not None:
                    failures.append(f"{title}：不该建流式会话，却给了 {name!r}")
                if want_text and want_text not in str(note):
                    failures.append(f"{title}：原因里应含 {want_text!r}，实际 {note!r}")

        check("选录音文件转写", "file", "doubao", False, "录音文件转写")
        check("豆包有 key", "stream", "doubao", True, "豆包")
        check("豆包没 key", "stream", "doubao", False, "缺 API Key")
        check("腾讯有密钥", "stream", "tencent", True, "腾讯云")
        check("腾讯没密钥", "stream", "tencent", False, "缺密钥")

        # 讯飞：只有 auto / xf_rtasr_llm 能进持续流式；经典 IAT 明确回落整段。
        SETTINGS.clear()
        SETTINGS.update({"voice.asr_mode": "stream", "voice.asr_vendor": "xunfei",
                         "voice.asr_service": "auto",
                         "__creds": {"xunfei_app_id": "app",
                                     "xunfei_api_key": "key",
                                     "xunfei_api_secret": "secret"}})
        fake_session = FakeSession()
        saved_xf = _install_fake_xunfei(fake_session)
        try:
            name, make, note = mic_listen.stream_available()
            if not callable(make):
                failures.append(f"讯飞 auto 应该能建持续流式，实际 {note!r}")
            else:
                if "讯飞" not in str(name):
                    failures.append(f"讯飞 auto 名字不对：{name!r}")
                session = make(on_final=lambda _text: None,
                               on_partial=lambda _text: None,
                               on_error=lambda _error: None,
                               log=lambda _msg: None, tag="测试")
                if XUNFEI_CALL.get("service") != "xf_rtasr_llm":
                    failures.append(f"讯飞 auto 实际服务应是 xf_rtasr_llm："
                                    f"{XUNFEI_CALL.get('service')!r}")
                for name_key, value in (("app_id", "app"), ("api_key", "key"),
                                        ("api_secret", "secret")):
                    if XUNFEI_CALL.get(name_key) != value:
                        failures.append(f"讯飞三项凭据没按 {name_key} 传入")
                blocked = {"end_window_size", "vad_silence_ms", "max_speak_ms", "engines"}
                passed = blocked & set(XUNFEI_CALL.get("kwargs") or {})
                if passed:
                    failures.append(f"讯飞会话不该收到豆包/腾讯参数：{sorted(passed)}")
                if session.start_calls != 0:
                    failures.append("工厂不该替调用方 start 会话")
                if getattr(session, "service", "") != "xf_rtasr_llm":
                    failures.append(f"会话没记录实际服务：{getattr(session, 'service', '')!r}")
                if getattr(session, "engine", "") != "":
                    failures.append(f"讯飞没有可选引擎，engine 应为空："
                                    f"{getattr(session, 'engine', '')!r}")

            SETTINGS.update({"voice.asr_service": "xf_rtasr_llm"})
            name, make, note = mic_listen.stream_available()
            if not callable(make):
                failures.append(f"讯飞明确 xf_rtasr_llm 应能建持续流式：{note!r}")
        finally:
            _restore_module(saved_xf)

        for title, service, want in (
                ("讯飞经典听写", "xf_iat_classic", ("经典", "整段", "回退")),
                ("讯飞听写大模型", "xf_iat_llm_2", ("整段",)),
        ):
            SETTINGS.update({"voice.asr_service": service})
            name, make, note = mic_listen.stream_available()
            if make is not None:
                failures.append(f"{title}不该建持续流式：{name!r}")
            for word in want:
                if word not in str(note):
                    failures.append(f"{title}原因里应含 {word!r}：{note!r}")

        SETTINGS.update({"voice.asr_service": "xf_rtasr_llm", "__creds": {}})
        name, make, note = mic_listen.stream_available()
        if make is not None or "缺密钥" not in str(note):
            failures.append(f"讯飞缺密钥应明确回落：{name!r} {note!r}")

        # 腾讯：auto 走全引擎链，明确服务只用一个引擎；工厂记录真实引擎/服务。
        SETTINGS.clear()
        SETTINGS.update({"voice.asr_mode": "stream", "voice.asr_vendor": "tencent",
                         "voice.asr_service": "auto",
                         "__tencent": ("app", "sid", "skey")})
        auto_session = FakeSession()
        saved_tx = _install_fake_tencent(auto_session, "16k_zh")
        try:
            name, make, note = mic_listen.stream_available()
            if not callable(make):
                failures.append(f"腾讯 auto 应该能建流式，实际 {note!r}")
            else:
                session = make(on_final=lambda _text: None)
                kwargs = TENCENT_CALL.get("kwargs") or {}
                if "engines" in kwargs:
                    failures.append(f"auto 不该把引擎钉死：{kwargs.get('engines')!r}")
                if kwargs.get("vad_silence_ms") != 600 or kwargs.get("max_speak_ms") != 8000:
                    failures.append(f"腾讯麦克风应保留 600/8000：{kwargs}")
                if getattr(session, "engine", "") != "16k_zh":
                    failures.append(f"腾讯 auto 没记录实际引擎：{getattr(session, 'engine', '')!r}")
                if getattr(session, "service", "") != "tx_stream_generic":
                    failures.append(f"腾讯 auto 降级后没记录真实服务："
                                    f"{getattr(session, 'service', '')!r}")
                if session.start_calls != 0:
                    failures.append("腾讯工厂不该替调用方 start 会话")
        finally:
            _restore_module(saved_tx)

        SETTINGS.update({"voice.asr_service": "tx_stream_2"})
        explicit_session = FakeSession()
        saved_tx = _install_fake_tencent(explicit_session, "16k_zh_en_2.0")
        try:
            _name, make, _note = mic_listen.stream_available()
            make(on_final=lambda _text: None)
            kwargs = TENCENT_CALL.get("kwargs") or {}
            if kwargs.get("engines") != ("16k_zh_en_2.0",):
                failures.append(f"明确选择的腾讯引擎没有生效：{kwargs}")
            if getattr(explicit_session, "service", "") != "tx_stream_2":
                failures.append(f"明确服务没记录：{getattr(explicit_session, 'service', '')!r}")
        finally:
            _restore_module(saved_tx)

        # runtime_state 不能把「有密钥/工厂能建」当成 stream_ready。
        _reset_stream_state(mic_listen)
        SETTINGS.clear()
        SETTINGS.update({"voice.asr_mode": "stream", "voice.asr_vendor": "xunfei",
                         "voice.asr_service": "xf_iat_classic",
                         "__creds": {"xunfei_app_id": "app",
                                     "xunfei_api_key": "key",
                                     "xunfei_api_secret": "secret"}})
        info = mic_listen.runtime_state()
        if info.get("stream_requested") is not True:
            failures.append(f"选了 stream 应标 stream_requested：{info.get('stream_requested')!r}")
        if info.get("stream_ready") is not False:
            failures.append(f"经典听写没有会话，不能标 stream_ready：{info.get('stream_ready')!r}")
        if "整段" not in str(info.get("stream_reason") or ""):
            failures.append(f"经典听写回退原因没带出来：{info.get('stream_reason')!r}")

        SETTINGS.update({"voice.asr_service": "auto"})
        info = mic_listen.runtime_state()
        if info.get("stream_available") is not True:
            failures.append(f"讯飞 auto 应标可用：{info.get('stream_available')!r}")
        if info.get("stream_ready") is not True:
            failures.append(f"配置可用时 stream_ready 应稳定为真：{info.get('stream_ready')!r}")
        if info.get("stream_active") is not False:
            failures.append(f"还没建连 stream_active 不能为真：{info.get('stream_active')!r}")

        mic_listen.STREAM_STATE.update({
            "enabled": True, "active": True, "service": "xf_rtasr_llm",
            "engine": "rtasr_llm", "finals": 2, "partials": 3,
            "last_error": "11201 licc failed", "error_hint": "当前应用未授权或未开通这个服务",
            "session": FakeSession(),
        })
        info = mic_listen.runtime_state()
        expected = {"stream_service": "xf_rtasr_llm", "stream_engine": "rtasr_llm",
                    "stream_partials": 3, "stream_finals": 2,
                    "stream_last_error": "11201 licc failed"}
        for key, value in expected.items():
            if info.get(key) != value:
                failures.append(f"运行态缺 {key}={value!r}：{info.get(key)!r}")
        if info.get("stream_ready") is not True or info.get("stream_active") is not True:
            failures.append(f"有活跃会话应标 ready/active：{info}")

        # 麦克风尾音/整段兜底按厂商区分：豆包 0.9s 尾音，讯飞 3.2s 兜底。
        tail_fn = getattr(mic_listen, "stream_tail_seconds", None)
        fallback_fn = getattr(mic_listen, "stream_fallback_seconds", None)
        for vendor, want_tail, want_fallback in (
                ("doubao", 0.9, 1.6),
                ("tencent", 0.5, 1.6),
                ("xunfei", 0.5, 3.2),
        ):
            SETTINGS["voice.asr_vendor"] = vendor
            if not callable(tail_fn):
                failures.append("缺 stream_tail_seconds(vendor)，watch 无法按厂商取尾音")
                break
            if not callable(fallback_fn):
                failures.append("缺 stream_fallback_seconds(vendor)，watch 无法按厂商取兜底截止")
                break
            if abs(float(tail_fn(vendor)) - want_tail) > 1e-9:
                failures.append(f"{vendor} 尾音应 {want_tail}s：{tail_fn(vendor)!r}")
            if abs(float(tail_fn()) - want_tail) > 1e-9:
                failures.append(f"{vendor} 读设置尾音应 {want_tail}s：{tail_fn()!r}")
            if abs(float(fallback_fn(vendor)) - want_fallback) > 1e-9:
                failures.append(f"{vendor} 兜底应 {want_fallback}s：{fallback_fn(vendor)!r}")
            if abs(float(fallback_fn()) - want_fallback) > 1e-9:
                failures.append(f"{vendor} 读设置兜底应 {want_fallback}s：{fallback_fn()!r}")

        for key in ("enabled", "active", "finals", "partials", "fallbacks", "reason",
                    "service", "engine", "last_error"):
            if key not in mic_listen.STREAM_STATE:
                failures.append(f"STREAM_STATE 缺字段 {key}")
    finally:
        _restore(saved)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("麦克风流式开关测试通过：讯飞持续/整段边界、腾讯真实引擎与服务、"
          "运行态字段和 start 所有权都正确")
    return 0


if __name__ == "__main__":
    sys.exit(main())
