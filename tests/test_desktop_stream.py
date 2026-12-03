"""电脑声音＝只有流式（固定窗口方案已删）。这条测试守新契约。

守六件事：
1. 没有可用流式服务（缺密钥 / 讯飞经典听写）→ `start()` 不启动线程，并明确告知；
2. 有 key 且有声 → 开流、持续 feed；讯飞持续流式不夹带豆包/腾讯参数；
3. 服务端终句回调 → 写进 STATE，并累计 finals / last_final_at；
4. 静音超过 STREAM_IDLE → 关流（按时长计费，不空转）；
5. 流式 on_error → 丢掉旧会话，下一次有声能重建；
6. 运行态字段齐全（ready/active/name/service/engine/finals/reason/last_error/last_final_at）。
"""
from __future__ import annotations

import os
import sys
import threading
import time
import types
from typing import ClassVar

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import numpy as np

import desktop_listen


class FakeRecorder:
    def __init__(self, amplitude: float, blocks: int) -> None:
        self.amplitude = amplitude
        self.left = blocks

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def record(self, numframes: int):
        self.left -= 1
        if self.left < 0:
            desktop_listen.STOP.set()
            return np.zeros((numframes, 2), dtype=np.float32)
        time.sleep(0.002)
        tone = np.sin(np.arange(numframes) * 2 * np.pi * 440 / 48000).astype(np.float32)
        return np.stack([tone * self.amplitude] * 2, axis=1)


class FakeAudioIn:
    def __init__(self, amplitude: float, blocks: int) -> None:
        self.amplitude = amplitude
        self.blocks = blocks

    def recorder(self, **_kwargs):
        return FakeRecorder(self.amplitude, self.blocks)


class FakeStream:
    """假的流式会话：记录 feed/start/stop，并可按脚本报错、终句、中间结果。"""

    instances: ClassVar[list] = []
    pending_fail_at: ClassVar[int | None] = None
    suppress_final: ClassVar[bool] = False

    def __init__(self, key="fake-key", *, on_final=None, on_partial=None,
                 on_error=None, log=None, **_kwargs):
        self.key = key
        self.on_final = on_final
        self.on_partial = on_partial
        self.on_error = on_error
        self.fed = 0
        self.started = False
        self.stopped = False
        self.fail_at = FakeStream.pending_fail_at
        FakeStream.pending_fail_at = None
        FakeStream.instances.append(self)

    def start(self, timeout: float = 10.0) -> None:
        self.started = True

    def feed(self, _pcm: bytes) -> None:
        self.fed += 1
        if self.fed == 1 and self.on_partial:
            self.on_partial("半句")
        if self.fed == 3 and self.on_final and not FakeStream.suppress_final:
            self.on_final("假流式终句")
        if self.fail_at and self.fed == self.fail_at and self.on_error:
            self.on_error(RuntimeError("11201 licc failed"))

    def is_closed(self) -> bool:
        return self.stopped

    def stop(self) -> None:
        self.stopped = True

    def join(self, timeout: float = 1.0) -> None:
        return None


def _reset_stream_state() -> None:
    desktop_listen.STREAM_STATE.update({
        "ready": False, "active": False, "name": "", "service": "",
        "engine": "", "finals": 0, "partials": 0, "reason": "",
        "last_error": "", "last_error_hint": "", "last_final_at": 0.0,
        "provider": "", "last_error_at": 0.0, "last_error_kind": "",
        "last_error_service": "", "finals_by_service": {},
        "errors_by_service": {},
    })


def run_session(amplitude: float, blocks: int, fail_at: int | None = None,
                provider: str = "", suppress_final: bool = False):
    lines: list[str] = []
    device = FakeAudioIn(amplitude, blocks)
    desktop_listen.STOP.clear()
    desktop_listen.STATE["text"] = ""
    desktop_listen.STATE["at"] = 0.0
    _reset_stream_state()
    desktop_listen.STREAM_STATE["provider"] = provider
    FakeStream.pending_fail_at = fail_at
    FakeStream.suppress_final = suppress_final
    desktop_listen._pick_audio_input = lambda *_a, **_k: (device, "loopback", "假声卡")
    desktop_listen._configured_service_hint = lambda: "tx_stream_generic"

    def _fake_make(**kwargs):
        return FakeStream("fake-key", **kwargs)

    desktop_listen._stream_factory = lambda: ("假Provider", _fake_make, "参数说明")

    errors: list[BaseException] = []

    def work() -> None:
        try:
            desktop_listen._session(lines.append, None)
        except BaseException as error:  # noqa: BLE001
            errors.append(error)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    thread.join(timeout=20.0)
    desktop_listen.STOP.set()
    return errors, lines


def _check_factories(failures: list[str]) -> None:
    from lib import settings, stt_creds

    real_get = settings.get
    real_cred_get = stt_creds.get
    real_doubao = stt_creds.doubao_key
    real_triple = stt_creds.tencent_triple
    values = {"desktop.asr_vendor": "xunfei", "desktop.asr_service": "auto",
              "desktop.stt_provider": "doubao", "asr.provider": "doubao",
              "desktop.end_window": 800}
    cred_values = {"xunfei_app_id": "app", "xunfei_api_key": "key",
                   "xunfei_api_secret": "secret"}
    try:
        settings.get = lambda key, default=None: values.get(key, default)
        stt_creds.get = lambda key, default="": str(cred_values.get(key, default) or "")

        # 讯飞持续流式：不能把豆包/腾讯参数混进来，也不能由工厂 start。
        captured: dict = {}
        fake_session = FakeStream()
        fake = types.ModuleType("asr_xunfei_stream")

        def fake_open(service, app_id="", api_key="", api_secret="", **kwargs):
            captured.update({"service": service, "app_id": app_id,
                             "api_key": api_key, "api_secret": api_secret,
                             "kwargs": dict(kwargs)})
            return fake_session

        fake.open_stream = fake_open
        previous = sys.modules.get("asr_xunfei_stream")
        sys.modules["asr_xunfei_stream"] = fake
        try:
            name, make, _note = desktop_listen._stream_factory()
            if not callable(make):
                failures.append(f"电脑声音讯飞 auto 应能建持续流式：{_note!r}")
            else:
                if "讯飞" not in str(name):
                    failures.append(f"电脑声音讯飞名字不对：{name!r}")
                session = make(on_final=lambda _text: None,
                               on_partial=lambda _text: None,
                               on_error=lambda _error: None,
                               log=lambda _msg: None, tag="电脑声音")
                if captured.get("service") != "xf_rtasr_llm":
                    failures.append(f"电脑声音讯飞实际服务不对：{captured}")
                blocked = {"end_window_size", "vad_silence_ms", "max_speak_ms", "engines"}
                passed = blocked & set(captured.get("kwargs") or {})
                if passed:
                    failures.append(f"电脑声音讯飞不该收豆包/腾讯参数：{sorted(passed)}")
                if session.started:
                    failures.append("电脑声音工厂不该替调用方 start 会话")
                if getattr(session, "service", "") != "xf_rtasr_llm":
                    failures.append(f"讯飞会话没记录实际服务："
                                    f"{getattr(session, 'service', '')!r}")
                if getattr(session, "engine", "") != "":
                    failures.append(f"讯飞没有可选引擎，engine 应为空："
                                    f"{getattr(session, 'engine', '')!r}")
        finally:
            if previous is None:
                sys.modules.pop("asr_xunfei_stream", None)
            else:
                sys.modules["asr_xunfei_stream"] = previous

        values.update({"desktop.asr_service": "xf_rtasr_llm"})
        _name, make, note = desktop_listen._stream_factory()
        if not callable(make):
            failures.append(f"电脑声音明确 xf_rtasr_llm 应能建持续流式：{note!r}")

        values.update({"desktop.asr_service": "xf_iat_classic"})
        _name, make, note = desktop_listen._stream_factory()
        if make is not None or "整段" not in str(note):
            failures.append(f"经典听写必须明确不能做电脑声音持续流式：{make!r} {note!r}")

        values.update({"desktop.asr_service": "auto"})
        cred_values.clear()
        _name, make, note = desktop_listen._stream_factory()
        if make is not None or "缺密钥" not in str(note):
            failures.append(f"讯飞缺密钥应明确停用：{make!r} {note!r}")

        # 腾讯：保留 600/8000，工厂记录真实引擎/服务；auto 时不钉死引擎。
        values.update({"desktop.asr_vendor": "tencent", "desktop.asr_service": "auto"})
        stt_creds.tencent_triple = lambda: ("a", "b", "c")
        import asr_tencent_stream

        captured.clear()
        tx_session = FakeStream()
        real_open = asr_tencent_stream.open_stream
        real_engine = asr_tencent_stream.ENGINE

        def fake_tx_open(*_args, **kwargs):
            captured.update(kwargs)
            return tx_session, "16k_zh"

        asr_tencent_stream.open_stream = fake_tx_open
        asr_tencent_stream.ENGINE = "16k_zh"   # 避免测试日志把「降级」打出来
        try:
            _name, make, _note = desktop_listen._stream_factory()
            session = make(on_final=lambda _text: None)
            if "engines" in captured:
                failures.append(f"电脑声音腾讯 auto 不该钉死引擎：{captured.get('engines')!r}")
            if captured.get("vad_silence_ms") != 600 or captured.get("max_speak_ms") != 8000:
                failures.append(f"电脑声音腾讯应保留 600/8000：{captured}")
            if getattr(session, "engine", "") != "16k_zh":
                failures.append(f"电脑声音腾讯没记录实际引擎："
                                f"{getattr(session, 'engine', '')!r}")
            if getattr(session, "service", "") != "tx_stream_generic":
                failures.append(f"电脑声音腾讯 auto 降级后没记录真实服务："
                                f"{getattr(session, 'service', '')!r}")
        finally:
            asr_tencent_stream.open_stream = real_open
            asr_tencent_stream.ENGINE = real_engine

        # 豆包仍按 end_window_size 传参，并记录实际服务。
        values.update({"desktop.asr_vendor": "doubao"})
        stt_creds.doubao_key = lambda: "test-key"
        import asr_doubao_stream

        db_captured: dict = {}
        real_doubao_stream = asr_doubao_stream.StreamRecognizer

        class FakeDoubao(FakeStream):
            def __init__(self, key, **kwargs):
                db_captured.update({"key": key, "kwargs": dict(kwargs)})
                super().__init__(key, **kwargs)

        asr_doubao_stream.StreamRecognizer = FakeDoubao
        try:
            _name, make, _note = desktop_listen._stream_factory()
            session = make(on_final=lambda _text: None)
            if db_captured.get("kwargs", {}).get("end_window_size") != 800:
                failures.append(f"电脑声音豆包断句窗口不对：{db_captured.get('kwargs')}")
            if getattr(session, "service", "") != "db_stream":
                failures.append(f"电脑声音豆包没记录实际服务："
                                f"{getattr(session, 'service', '')!r}")
        finally:
            asr_doubao_stream.StreamRecognizer = real_doubao_stream
    finally:
        settings.get = real_get
        stt_creds.get = real_cred_get
        stt_creds.doubao_key = real_doubao
        stt_creds.tencent_triple = real_triple


def main() -> int:
    failures: list[str] = []

    _check_factories(failures)

    if not hasattr(desktop_listen, "STREAM_STATE"):
        failures.append("desktop_listen 没有运行态 STREAM_STATE，无法提供 /asr/state 的实际字段")
        for line in failures:
            print("  [失败]", line)
        print(f"电脑声音流式测试：{len(failures)} 项失败")
        return 1

    # 运行态字段必须齐全，默认不是「已连上」。
    for key in ("ready", "active", "name", "service", "engine", "finals",
                "partials", "reason", "last_error", "last_final_at"):
        if key not in desktop_listen.STREAM_STATE:
            failures.append(f"desktop STREAM_STATE 缺字段 {key}")
    if desktop_listen.runtime_state().get("ready") is not False:
        failures.append("还没配置/建会话时 ready 不能为真")

    # 先把假的流式模块塞进去（desktop_listen 在循环里 import 它）
    stub = types.ModuleType("asr_doubao_stream")
    stub.StreamRecognizer = FakeStream
    sys.modules["asr_doubao_stream"] = stub

    # 1) 有声 → 开流 + 持续 feed + 终句/中间结果进 STATE
    FakeStream.instances.clear()
    errors, lines = run_session(0.3, 60)
    if errors:
        failures.append(f"有声场景抛异常：{type(errors[0]).__name__}: {errors[0]}")
    if not FakeStream.instances:
        failures.append("有声音却没开流式会话")
    else:
        session = FakeStream.instances[0]
        if not session.started:
            failures.append("会话没 start")
        if session.fed < 3:
            failures.append(f"只 feed 了 {session.fed} 次，应该持续推")
    if desktop_listen.STATE["text"] != "假流式终句":
        failures.append(f"终句没写进 STATE：{desktop_listen.STATE['text']!r}")
    if desktop_listen.STREAM_STATE["finals"] < 1:
        failures.append(f"终句没累计 finals：{desktop_listen.STREAM_STATE['finals']!r}")
    if not desktop_listen.STREAM_STATE["last_final_at"]:
        failures.append("终句没记录 last_final_at")
    if desktop_listen.STREAM_STATE["partials"] < 1:
        failures.append(f"中间结果没累计 partials："
                        f"{desktop_listen.STREAM_STATE['partials']!r}")
    if not any("流式识别已连上" in one for one in lines):
        failures.append(f"没有「流式识别已连上」日志：{lines[:3]}")

    # 2) 静音 → 不开流（也不白计费）
    FakeStream.instances.clear()
    errors, lines = run_session(0.0, 40)
    if FakeStream.instances:
        failures.append("静音时不该开流式会话")

    # 3) on_error → 丢旧会话，下一次有声重建
    FakeStream.instances.clear()
    errors, lines = run_session(0.3, 120, fail_at=2, provider="xunfei",
                                suppress_final=True)
    if errors:
        failures.append(f"报错场景抛异常：{type(errors[0]).__name__}: {errors[0]}")
    if len(FakeStream.instances) < 2:
        failures.append(f"报错后没有重建会话（只建了 {len(FakeStream.instances)} 个）")
    else:
        first, second = FakeStream.instances[0], FakeStream.instances[1]
        if not first.stopped:
            failures.append("报错的旧会话没被停掉")
        if not second.started:
            failures.append("下一次有声没有重建并 start")
    if "11201" not in str(desktop_listen.STREAM_STATE.get("last_error") or ""):
        failures.append(f"报错没记录 last_error："
                        f"{desktop_listen.STREAM_STATE.get('last_error')!r}")
    if "未授权" not in str(desktop_listen.STREAM_STATE.get("last_error_hint") or ""):
        failures.append(f"讯飞 11201 没按未授权分类："
                        f"{desktop_listen.STREAM_STATE.get('last_error_hint')!r}")

    # 4) 没有流式提供商 → start() 直接不启动
    calls = {"thread": 0}
    real_thread = desktop_listen.threading.Thread

    class CountingThread(real_thread):
        def __init__(self, *args, **kwargs):
            calls["thread"] += 1
            super().__init__(*args, **kwargs)

    desktop_listen.threading.Thread = CountingThread
    desktop_listen._stream_factory = lambda: ("", None, "讯飞经典听写只能整段识别")
    said: list[str] = []
    try:
        desktop_listen.start(printer=said.append)
    finally:
        desktop_listen.threading.Thread = real_thread
    if calls["thread"]:
        failures.append("没有流式提供商时不该起监听线程")
    if not any("没启动" in one for one in said):
        failures.append(f"没有流式提供商时没有明确提示：{said}")
    if desktop_listen.STREAM_STATE.get("ready") is not False:
        failures.append("没有流式提供商时 ready 必须为假")
    if "整段" not in str(desktop_listen.STREAM_STATE.get("reason") or ""):
        failures.append(f"停用原因没写进运行态："
                        f"{desktop_listen.STREAM_STATE.get('reason')!r}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"电脑声音流式测试：{len(failures)} 项失败")
        return 1
    print("电脑声音流式测试：全部通过（含讯飞持续流式、真实引擎/服务、"
          "on_error 重建和运行态字段）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
