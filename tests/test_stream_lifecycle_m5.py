"""M5 流式生命周期专项：会话隔离、收尾、后台建连和授权证据。

这些用例只使用内存假会话，不联网、不读真实配置、不改进程：
1. 麦克风：旧 session 的迟到 error/final 不能影响新 session；新建前先 join 旧会话；
   shutdown 必须等终句回调并消费；generation 取消后不能再起计费会话。
2. 电脑声音：旧 session 不能覆盖新 STATE/active；工厂/探测在后台，音频主循环
   仍消费有界队列；工厂异常可见且能重连；start/stop join 旧线程。
3. 授权：按 service 的 last_final_at/last_error_at 最近证据优先，mic/desktop 合并
   不能后写覆盖先写；原始错误用 error_kind，不用 explain 的翻译猜鉴权。

跑法：
    python -X utf8 tests/test_stream_lifecycle_m5.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
import types
from typing import ClassVar
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import desktop_listen
import hub_handlers_controls as handlers
import mic_listen
from lib import asr_matrix

FAILS: list[str] = []


def check(title: str, condition: bool, detail="") -> None:
    if not condition:
        FAILS.append(f"{title}：{detail}")


def wait_for(predicate, timeout: float = 4.0) -> bool:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return True
        time.sleep(0.01)
    return predicate()


class FakeMicSession:
    def __init__(self, service: str = "", *, stop_final: str = "",
                 join_delay: float = 0.0, final_after_join: str = ""):
        self.service = service
        self.engine = ""
        self.started = 0
        self.stopped = False
        self.joined = False
        self.join_timeout = None
        self.events: list = []
        self.stop_final = stop_final
        self.join_delay = join_delay
        self.final_after_join = final_after_join
        self.on_final = None
        self.on_partial = None
        self.on_error = None

    def start(self, timeout: float = 8.0) -> None:
        self.started += 1
        self.events.append("start")

    def stop(self) -> None:
        self.stopped = True
        self.events.append("stop")
        if self.stop_final and callable(self.on_final):
            self.on_final(self.stop_final)

    def join(self, timeout: float = 1.0) -> None:
        self.join_timeout = timeout
        self.events.append(("join", timeout))
        if self.join_delay:
            time.sleep(min(float(timeout or self.join_delay), self.join_delay))
            if not self.final_after_join:
                self.joined = True
                return
        if self.final_after_join and callable(self.on_final):
            self.on_final(self.final_after_join)
            self.final_after_join = ""
        self.joined = True

    def feed(self, _pcm: bytes) -> None:
        self.events.append("feed")

    def is_closed(self) -> bool:
        return self.stopped

    def emit_error(self, text: str) -> None:
        if callable(self.on_error):
            self.on_error(text)

    def emit_final(self, text: str) -> None:
        if callable(self.on_final):
            self.on_final(text)


def _attach(session: FakeMicSession, kwargs: dict) -> FakeMicSession:
    session.on_final = kwargs.get("on_final")
    session.on_partial = kwargs.get("on_partial")
    session.on_error = kwargs.get("on_error")
    return session


def case_mic_supervisor_isolation() -> None:
    logs: list[str] = []
    state: dict = {}
    sup = mic_listen.StreamSupervisor(
        generation=None, printer=logs.append, vendor="xunfei", state=state)
    a = FakeMicSession("xf_rtasr_llm")

    def make_a(**kwargs):
        return _attach(a, kwargs)

    sup.request_open(make_a, service_hint="xf_rtasr_llm")
    check("麦克风 A 会话建立", wait_for(lambda: sup.current_session() is a),
          getattr(sup.current_session(), "service", ""))
    sup.stop_current("这一句说完了")

    b = FakeMicSession("xf_rtasr_llm")

    def make_b(**kwargs):
        b.old_joined_at_factory = a.joined
        return _attach(b, kwargs)

    sup.request_open(make_b, service_hint="xf_rtasr_llm")
    check("麦克风 B 会话建立", wait_for(lambda: sup.current_session() is b))
    check("新建前已 join 旧会话", getattr(b, "old_joined_at_factory", False) is True)
    check("旧会话 join 超时不是 1 秒", a.join_timeout is not None
          and a.join_timeout != 1.0, a.join_timeout)

    # A 的迟到错误不能 drop B，也不能覆盖 B 的错误状态。
    a.emit_error("11201 old-session-late")
    check("旧错误不能 drop 新会话", sup.current_session() is b and not b.stopped)
    check("旧错误没有覆盖新状态", "old-session-late" not in str(state.get("last_error") or ""),
          state.get("last_error"))
    check("新会话仍 active", state.get("active") is True, state)

    # A 的迟到终句不能进入新会话的队列。
    a.emit_final("旧会话迟到的字")
    check("旧终句不能进入新会话", sup.take_finals() == [], sup.take_finals())
    b.emit_final("新会话的字")
    got = sup.take_finals()
    check("新终句只消费一次", [text for _handle, text, _at in got] == ["新会话的字"], got)
    check("新终句写入 service 证据",
          bool((state.get("finals_by_service") or {}).get("xf_rtasr_llm")), state)
    sup.cancel()


def case_mic_supervisor_shutdown_final() -> None:
    logs: list[str] = []
    state: dict = {}
    sup = mic_listen.StreamSupervisor(
        generation=None, printer=logs.append, vendor="xunfei", state=state)
    session = FakeMicSession("xf_rtasr_llm", stop_final="停止时的终句",
                             join_delay=1.2)

    def make(**kwargs):
        return _attach(session, kwargs)

    sup.request_open(make, service_hint="xf_rtasr_llm")
    check("shutdown 前会话建立", wait_for(lambda: sup.current_session() is session))
    started = time.time()
    finals = sup.shutdown()
    elapsed = time.time() - started
    texts = [text for _handle, text, _at in finals]
    check("shutdown 等到了 join 收尾", elapsed >= 1.0, elapsed)
    check("shutdown 消费停止时终句", "停止时的终句" in texts, texts)
    check("shutdown join 不是 1 秒截断", session.join_timeout is None
          or session.join_timeout > 1.0, session.join_timeout)
    check("shutdown 后没有当前会话", sup.current_session() is None)


def case_mic_supervisor_failure_generation() -> None:
    logs: list[str] = []
    state: dict = {}
    old_kind = getattr(asr_matrix, "error_kind", None)
    calls: list[tuple] = []
    try:
        asr_matrix.error_kind = (
            lambda message, vendor="": calls.append((message, vendor)) or "credentials")
        sup = mic_listen.StreamSupervisor(
            generation=None, printer=logs.append, vendor="xunfei", state=state)

        def boom(**_kwargs):
            raise RuntimeError("建连 boom")

        sup.request_open(boom, service_hint="tx_stream_generic")
        check("启动失败记下原始错误",
              wait_for(lambda: state.get("last_error") == "建连 boom"),
              state.get("last_error"))
        check("启动失败记下尝试的服务",
              state.get("last_error_service") == "tx_stream_generic",
              state.get("last_error_service"))
        check("启动失败错误走 error_kind",
              state.get("last_error_kind") == "credentials", state.get("last_error_kind"))
        check("error_kind 收到原始错误与厂商",
              calls and calls[-1][0] == "建连 boom" and calls[-1][1] == "xunfei", calls)

        started = threading.Event()
        release = threading.Event()
        late = FakeMicSession("tx_stream_generic")
        sup2 = mic_listen.StreamSupervisor(
            generation=None, printer=logs.append, vendor="xunfei", state=state)

        def blocking(**kwargs):
            started.set()
            release.wait(3.0)
            return _attach(late, kwargs)

        sup2.request_open(blocking, service_hint="tx_stream_generic")
        check("阻塞工厂已开始", started.wait(2.0))
        sup2.cancel()
        release.set()
        time.sleep(0.3)
        check("取消后迟到会话没有 start", late.started == 0, late.events)
        check("取消后迟到会话被 stop/至少不活跃",
              late.stopped is True or late.started == 0, late.events)
        check("取消后不发布迟到会话", sup2.current_session() is None)
    finally:
        if old_kind is None:
            try:
                delattr(asr_matrix, "error_kind")
            except AttributeError:
                pass
        else:
            asr_matrix.error_kind = old_kind


def case_mic_watch_finally() -> None:
    """watch 退出时消费终句并 flush pending，不靠 1 秒 join 截断。"""
    emitted: list[str] = []
    logs: list[str] = []
    stop_event = threading.Event()
    sessions: list = []

    class FakeVad:
        def __init__(self):
            self.calls = 0

        def accept_waveform(self, _samples):
            self.calls += 1

        def is_speech_detected(self):
            return self.calls <= 4

        def empty(self):
            return True

    class CleanupSession(FakeMicSession):
        def __init__(self, **kwargs):
            super().__init__("xf_rtasr_llm", final_after_join="退出时的终句",
                             join_delay=1.2)
            _attach(self, kwargs)
            self.fed = 0

        def feed(self, _pcm):
            self.fed += 1
            if self.fed == 1:
                self.emit_final("循环里的终句")

    class FakeRawInputStream:
        def __init__(self, **_kwargs):
            self.reads = 0

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self, frames):
            self.reads += 1
            time.sleep(0.005)
            return b"\x00\x00" * frames, False

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.RawInputStream = FakeRawInputStream
    previous_sd = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = fake_sd

    def make(**kwargs):
        session = CleanupSession(**kwargs)
        sessions.append(session)
        return session

    def fake_stream_available():
        return "测试", make, "测试"

    try:
        with mock.patch.object(mic_listen, "build_vad", lambda **_kw: FakeVad()), \
                mock.patch.object(mic_listen, "build_recognizer",
                                  side_effect=RuntimeError("只测流式")), \
                mock.patch.object(mic_listen, "stream_available", fake_stream_available), \
                mock.patch.object(mic_listen, "_mic_setting",
                                  side_effect=lambda _name, _cfg, default: (
                                      0.01 if "_silence" in _name else
                                      999.0 if "_merge" in _name else default)), \
                mock.patch.object(mic_listen, "emit", emitted.append):
            import config as app_config
            with mock.patch.object(app_config, "load", dict), \
                    mock.patch("lib.settings.get", lambda _key, default=None: default):
                thread = threading.Thread(
                    target=mic_listen.watch,
                    args=(lambda: False, logs.append, None, stop_event),
                    daemon=True)
                thread.start()
                check("watch 启动了流式会话", wait_for(lambda: bool(sessions), 3.0))
                time.sleep(0.4)
                stop_event.set()
                thread.join(10.0)
    finally:
        if previous_sd is None:
            sys.modules.pop("sounddevice", None)
        else:
            sys.modules["sounddevice"] = previous_sd

    check("watch 线程退出", not thread.is_alive())
    joined = "，".join(emitted)
    check("watch 退出消费循环终句", "循环里的终句" in joined, emitted)
    check("watch 退出消费停止终句", "退出时的终句" in joined, emitted)


def _watch_fallback_probe(vendor: str, first_wait: float, check_wait: float,
                          final_wait: float | None = None,
                          block_make: bool = True) -> dict:
    """跑一次 watch：确认 1.6s 不抢跑、3.2s 才允许讯飞整段兜底。"""
    import numpy as np

    import asr_upload

    stop_event = threading.Event()
    release = threading.Event()
    started = threading.Event()
    transcribe_at: list[float] = []
    seen: dict = {"tail": [], "fallback": []}
    logs: list[str] = []

    class TimedVad:
        def __init__(self):
            self.calls = 0
            self.segments = [types.SimpleNamespace(
                samples=np.zeros(1600, dtype=np.float32))]

        def accept_waveform(self, _samples):
            self.calls += 1

        def is_speech_detected(self):
            return self.calls <= 3

        def empty(self):
            return not self.segments

        @property
        def front(self):
            return self.segments[0]

        def pop(self):
            self.segments.pop(0)

    class FakeRawInputStream:
        def __init__(self, **_kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_exc):
            return False

        def read(self, frames):
            time.sleep(0.005)
            return b"\x00\x00" * frames, False

    class ConnectingSession(FakeMicSession):
        def __init__(self, **kwargs):
            super().__init__("xf_rtasr_llm")
            _attach(self, kwargs)

    def blocking_make(**kwargs):
        started.set()
        if block_make:
            release.wait(5.0)
        return ConnectingSession(**kwargs)

    def fake_stream_available():
        return "测试", blocking_make, "测试"

    def tail_spy(one_vendor=None):
        seen["tail"].append(one_vendor)
        return 0.9 if (one_vendor or vendor) == "doubao" else 0.5

    def fallback_spy(one_vendor=None):
        seen["fallback"].append(one_vendor)
        return 3.2 if (one_vendor or vendor) == "xunfei" else 1.6

    def fake_transcribe(_recognizer, _audio):
        transcribe_at.append(time.time())
        return ""

    fake_sd = types.ModuleType("sounddevice")
    fake_sd.RawInputStream = FakeRawInputStream
    previous_sd = sys.modules.get("sounddevice")
    sys.modules["sounddevice"] = fake_sd
    import config as app_config
    try:
        with mock.patch.object(mic_listen, "build_vad", lambda **_kw: TimedVad()), \
                mock.patch.object(mic_listen, "build_recognizer",
                                  return_value=object()), \
                mock.patch.object(mic_listen, "stream_available", fake_stream_available), \
                mock.patch.object(mic_listen, "stream_tail_seconds", tail_spy,
                                  create=True), \
                mock.patch.object(mic_listen, "stream_fallback_seconds", fallback_spy,
                                  create=True), \
                mock.patch.object(mic_listen, "transcribe", fake_transcribe), \
                mock.patch.object(asr_upload, "warmup_host", lambda: ""), \
                mock.patch.object(mic_listen, "_mic_setting",
                                  side_effect=lambda _name, _cfg, default: (
                                      0.01 if "_silence" in _name else
                                      999.0 if "_merge" in _name else default)), \
                mock.patch.object(mic_listen, "emit", lambda _text: None), \
                mock.patch.object(app_config, "load", dict), \
                mock.patch("lib.settings.get",
                           side_effect=lambda key, default=None: (
                               vendor if key == "voice.asr_vendor" else default)):
            thread = threading.Thread(
                target=mic_listen.watch,
                args=(lambda: False, logs.append, None, stop_event),
                daemon=True)
            thread.start()
            check(f"{vendor} 会话开始建连", started.wait(2.0))
            # 等 VAD 真正把这一句交给兜底逻辑，再从那一刻开始量 1.6/3.2。
            wait_for(lambda: bool(seen.get("fallback")), 3.0)
            time.sleep(first_wait)
            early = list(transcribe_at)
            time.sleep(max(0.0, check_wait - first_wait))
            middle = list(transcribe_at)
            if final_wait is not None:
                time.sleep(max(0.0, final_wait - check_wait))
            late = list(transcribe_at)
            stop_event.set()
            release.set()
            thread.join(10.0)
    finally:
        if previous_sd is None:
            sys.modules.pop("sounddevice", None)
        else:
            sys.modules["sounddevice"] = previous_sd

    return {"early": early, "middle": middle, "late": late,
            "seen": seen, "alive": thread.is_alive()}


def case_mic_fallback_vendor_timing() -> None:
    # 讯飞实测终句 2.137s：1.6s 不能抢跑，3.2s 才允许整段兜底。
    probe = _watch_fallback_probe("xunfei", first_wait=1.7, check_wait=3.0,
                                  final_wait=3.5)
    check("讯飞 1.7s 不调用整段兜底", probe["early"] == [], probe["early"])
    check("讯飞 3.0s 仍未到 3.2s 截止，不兜底", probe["middle"] == [], probe["middle"])
    check("讯飞超过 3.2s 才允许整段兜底", len(probe["late"]) == 1, probe["late"])
    check("watch 用厂商值调用兜底辅助函数",
          "xunfei" in (probe["seen"].get("fallback") or []),
          probe["seen"].get("fallback"))
    check("watch 用厂商值调用尾音辅助函数",
          "xunfei" in (probe["seen"].get("tail") or []),
          probe["seen"].get("tail"))
    check("讯飞兜底探针线程退出", probe["alive"] is False)

    # 腾讯保持 1.6s；1.8s 已经允许兜底。
    probe = _watch_fallback_probe("tencent", first_wait=1.8, check_wait=1.8,
                                  block_make=False)
    check("腾讯 1.8s 允许整段兜底", len(probe["early"]) == 1, probe["early"])
    check("腾讯兜底截止仍是 1.6s",
          probe["seen"].get("fallback") and probe["seen"]["fallback"][0] == "tencent",
          probe["seen"].get("fallback"))
    check("腾讯兜底探针线程退出", probe["alive"] is False)


# ---------------------------------------------------------------- desktop


class FakeRecorder:
    def __init__(self, amplitude: float = 0.3, blocks: int | None = None):
        self.amplitude = amplitude
        self.left = blocks
        self.reads = 0

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def record(self, numframes: int):
        import numpy as np

        self.reads += 1
        if self.left is not None:
            self.left -= 1
            if self.left < 0:
                desktop_listen.STOP.set()
        time.sleep(0.005)
        tone = np.sin(np.arange(numframes) * 2 * np.pi * 440 / 48000).astype(np.float32)
        return np.stack([tone * self.amplitude] * 2, axis=1)


class FakeAudioIn:
    def __init__(self, recorder: FakeRecorder):
        self._recorder = recorder

    def recorder(self, **_kwargs):
        return self._recorder


class FakeDesktopSession:
    def __init__(self, service: str = "tx_stream_generic", *, stop_final: str = "",
                 join_delay: float = 0.0, final_after_join: str = ""):
        self.service = service
        self.engine = "16k_zh"
        self.started = 0
        self.stopped = False
        self.joined = False
        self.join_timeout = None
        self.on_final = None
        self.on_partial = None
        self.on_error = None
        self.stop_final = stop_final
        self.join_delay = join_delay
        self.final_after_join = final_after_join
        self.events: list = []

    def start(self, timeout: float = 10.0) -> None:
        self.started += 1

    def feed(self, _pcm: bytes) -> None:
        return None

    def stop(self) -> None:
        self.stopped = True
        self.events.append("stop")
        if self.stop_final and callable(self.on_final):
            self.on_final(self.stop_final)

    def join(self, timeout: float = 1.0) -> None:
        self.join_timeout = timeout
        self.events.append(("join", timeout))
        if self.join_delay:
            time.sleep(min(float(timeout or self.join_delay), self.join_delay))
        if self.final_after_join and callable(self.on_final):
            self.on_final(self.final_after_join)
            self.final_after_join = ""
        self.joined = True

    def is_closed(self) -> bool:
        return self.stopped

    def emit_error(self, text: str) -> None:
        if callable(self.on_error):
            self.on_error(text)

    def emit_final(self, text: str) -> None:
        if callable(self.on_final):
            self.on_final(text)


def _attach_desktop(session: FakeDesktopSession, kwargs: dict) -> FakeDesktopSession:
    session.on_final = kwargs.get("on_final")
    session.on_partial = kwargs.get("on_partial")
    session.on_error = kwargs.get("on_error")
    return session


def _reset_desktop() -> None:
    desktop_listen.STOP.clear()
    desktop_listen.STATE.update({"text": "", "at": 0.0, "app": ""})
    desktop_listen.STREAM_STATE.update({
        "ready": False, "active": False, "name": "", "service": "", "engine": "",
        "finals": 0, "partials": 0, "reason": "", "last_error": "",
        "last_error_hint": "", "last_final_at": 0.0, "provider": "",
        "last_error_at": 0.0, "last_error_kind": "", "last_error_service": "",
        "finals_by_service": {}, "errors_by_service": {},
    })


def _run_desktop_session(recorder: FakeRecorder, factory, timeout: float = 8.0):
    _reset_desktop()
    desktop_listen._pick_audio_input = lambda *_a, **_k: (
        FakeAudioIn(recorder), "loopback", "假声卡")
    desktop_listen._configured_service_hint = lambda: "tx_stream_generic"
    desktop_listen._stream_factory = factory
    errors: list[BaseException] = []

    def work():
        try:
            desktop_listen._session(lambda _msg: None, None)
        except BaseException as error:  # noqa: BLE001
            errors.append(error)

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    return thread, errors


def case_desktop_old_session_isolation() -> None:
    a = FakeDesktopSession("tx_stream_2")
    b = FakeDesktopSession("tx_stream_generic")
    made: list[FakeDesktopSession] = []

    def make(**kwargs):
        session = a if not made else b
        made.append(session)
        return _attach_desktop(session, kwargs)

    recorder = FakeRecorder(blocks=500)
    thread, errors = _run_desktop_session(recorder, lambda: ("腾讯云", make, "测试"))
    check("桌面会话 A 启动", wait_for(lambda: made and a.started))
    a.emit_error("4003 服务未开通")
    check("桌面错误后建立 B", wait_for(lambda: len(made) >= 2 and b.started), made)
    a.emit_final("旧会话的字")
    time.sleep(0.1)
    check("旧终句不能覆盖新 STATE", desktop_listen.STATE["text"] != "旧会话的字",
          desktop_listen.STATE["text"])
    check("旧终句不能覆盖新 active",
          desktop_listen.STREAM_STATE.get("active") is True,
          desktop_listen.STREAM_STATE)
    b.emit_final("新会话的字")
    check("新终句写入 STATE", wait_for(
        lambda: desktop_listen.STATE["text"] == "新会话的字", 2.0),
        desktop_listen.STATE["text"])
    desktop_listen.STOP.set()
    thread.join(10.0)
    check("桌面隔离用例无异常", not errors, errors[:1])


def case_desktop_factory_blocking() -> None:
    started = threading.Event()
    release = threading.Event()
    session = FakeDesktopSession()

    def slow_factory():
        started.set()
        release.wait(5.0)
        return "腾讯云", (lambda **kwargs: _attach_desktop(session, kwargs)), "测试"

    recorder = FakeRecorder(amplitude=0.3, blocks=500)
    thread, errors = _run_desktop_session(recorder, slow_factory)
    check("后台工厂已开始", started.wait(2.0))
    time.sleep(0.35)
    check("工厂阻塞时音频仍在消费", recorder.reads > 3, recorder.reads)
    release.set()
    check("工厂返回后会话建立", wait_for(lambda: session.started, 4.0), session.events)
    desktop_listen.STOP.set()
    thread.join(10.0)
    check("工厂阻塞用例无异常", not errors, errors[:1])


def case_desktop_factory_exception_reconnect() -> None:
    calls = {"n": 0}
    session = FakeDesktopSession()

    def factory():
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("factory boom")
        return "腾讯云", (lambda **kwargs: _attach_desktop(session, kwargs)), "测试"

    recorder = FakeRecorder(amplitude=0.3, blocks=500)
    thread, errors = _run_desktop_session(recorder, factory)
    check("工厂异常记入 last_error",
          wait_for(lambda: "factory boom" in str(
              desktop_listen.STREAM_STATE.get("last_error") or ""), 2.0),
          desktop_listen.STREAM_STATE.get("last_error"))
    check("工厂异常后能重连", wait_for(lambda: session.started, 5.0),
          desktop_listen.STREAM_STATE)
    check("失败后 ready 不假装可用", desktop_listen.STREAM_STATE.get("ready") is True,
          desktop_listen.STREAM_STATE)
    session.emit_final("重连后的终句")
    check("新终句清掉旧错误",
          wait_for(lambda: desktop_listen.STREAM_STATE.get("last_error") == "", 2.0),
          desktop_listen.STREAM_STATE.get("last_error"))
    desktop_listen.STOP.set()
    thread.join(10.0)
    check("工厂异常用例无异常", not errors, errors[:1])


def case_desktop_stop_final_not_truncated() -> None:
    session = FakeDesktopSession("tx_stream_generic", final_after_join="收尾终句",
                                 join_delay=1.2)

    def make(**kwargs):
        return _attach_desktop(session, kwargs)

    recorder = FakeRecorder(amplitude=0.3, blocks=500)
    thread, errors = _run_desktop_session(recorder, lambda: ("腾讯云", make, "测试"))
    check("收尾用例会话启动", wait_for(lambda: session.started, 3.0))
    desktop_listen.STOP.set()
    thread.join(10.0)
    check("收尾终句没有被 1 秒截断",
          "收尾终句" in str(desktop_listen.STATE.get("text") or ""),
          desktop_listen.STATE.get("text"))
    check("收尾 join 不是 1 秒", session.join_timeout is None
          or session.join_timeout > 1.0, session.join_timeout)
    check("收尾用例无异常", not errors, errors[:1])


def case_desktop_start_stops_old_without_provider() -> None:
    old_exited = threading.Event()
    entered = threading.Event()
    calls = {"n": 0}

    def fake_watch(_printer, _epoch):
        calls["n"] += 1
        entered.set()
        while not desktop_listen.STOP.is_set():
            time.sleep(0.01)
        old_exited.set()

    old_watch = desktop_listen.watch
    old_factory = desktop_listen._stream_factory
    try:
        desktop_listen.watch = fake_watch
        desktop_listen._stream_factory = lambda: ("腾讯云", lambda **_k: None, "测试")
        desktop_listen.STOP.clear()
        desktop_listen.start(printer=lambda _msg: None)
        check("旧监听线程启动", entered.wait(2.0))
        desktop_listen._stream_factory = lambda: ("", None, "缺密钥")
        desktop_listen.start(printer=lambda _msg: None)
        check("无可用厂商时 start 也停旧线程", old_exited.wait(3.0))
        check("无可用厂商时没有误开第二条监听", calls["n"] == 1, calls)
    finally:
        desktop_listen.STOP.set()
        desktop_listen.watch = old_watch
        desktop_listen._stream_factory = old_factory


# ---------------------------------------------------------------- auth


class FakeMatrix:
    AUTHORIZATION_UNDETECTED = "未检测"
    AUTHORIZATION_GRANTED = "已授权"
    AUTHORIZATION_DENIED = "未授权"
    ERROR_KIND_LABELS: ClassVar[dict] = {
        "unauthorized": "未授权", "credentials": "密钥错误",
        "quota": "额度不足", "protocol": "协议不支持", "unknown": "未分类"}

    def __init__(self, kinds: dict):
        self.kinds = kinds
        self.calls: list[tuple] = []

    def error_kind(self, message, vendor=""):
        self.calls.append((message, vendor))
        for token, kind in self.kinds.items():
            if token in str(message):
                return kind
        return "unknown"

    def explain(self, _message, _vendor=""):
        # 故意返回鉴权字样：授权分类不能靠翻译后的 hint 猜。
        return "鉴权失败（翻译提示）"


def _auth_state(**overrides) -> dict:
    state = {
        "asr": {"mode": "stream", "vendor": "xunfei", "service": "auto"},
        "stream_service": "xf_rtasr_llm",
        "stream_finals": 0,
        "stream_final_at": 0.0,
        "stream_last_error": "",
        "stream_last_error_at": 0.0,
        "stream_final_by_service": {},
        "stream_error_by_service": {},
        "desktop": {"provider": "tencent", "service": "", "active": False,
                    "finals": 0, "last_final_at": 0.0, "last_error": "",
                    "last_error_at": 0.0, "final_by_service": {},
                    "error_by_service": {}},
        "last_route": {},
    }
    state.update(overrides)
    return state


def case_authorization_evidence() -> None:
    matrix = FakeMatrix({"11201": "unauthorized", "429": "quota", "boom": "protocol"})
    # 1) 错误在前、终句在后 -> 已授权。
    state = _auth_state(
        stream_final_by_service={"xf_rtasr_llm": {"last_final_at": 200.0}},
        stream_error_by_service={"xf_rtasr_llm": {
            "last_error_at": 100.0, "last_error": "11201", "error_kind": "unauthorized"}},
        stream_finals=1, stream_final_at=200.0)
    auth = handlers._authorization(state, matrix)
    check("最近的终句覆盖旧错误", auth.get("xf_rtasr_llm") == "已授权", auth)

    # 2) 终句在前、账号错误在后 -> 未授权。
    state = _auth_state(
        stream_final_by_service={"xf_rtasr_llm": {"last_final_at": 100.0}},
        stream_error_by_service={"xf_rtasr_llm": {
            "last_error_at": 200.0, "last_error": "11201", "error_kind": "unauthorized"}},
        stream_finals=1, stream_final_at=100.0)
    auth = handlers._authorization(state, matrix)
    check("最近的账号错误覆盖旧终句", auth.get("xf_rtasr_llm") == "未授权", auth)

    # 3) 最近错误是 quota，但 explain 翻成“鉴权失败”：不能靠 hint 判未授权。
    state = _auth_state(
        stream_final_by_service={"xf_rtasr_llm": {"last_final_at": 100.0}},
        stream_error_by_service={"xf_rtasr_llm": {
            "last_error_at": 200.0, "last_error": "429", "error_kind": "quota"}},
        stream_finals=1, stream_final_at=100.0)
    auth = handlers._authorization(state, matrix)
    check("quota 错误输出自己的分类文案，不按翻译 hint 判未授权",
          auth.get("xf_rtasr_llm") == "额度不足", auth)
    check("授权分类读取原始错误 error_kind",
          any(call[0] == "429" for call in matrix.calls), matrix.calls)

    # 4) mic/desktop 合并按时间，不允许 desktop 后写覆盖 mic 的较新证据。
    state = _auth_state(
        stream_service="tx_stream_2",
        stream_final_by_service={"tx_stream_2": {"last_final_at": 300.0}},
        stream_finals=1, stream_final_at=300.0,
        desktop={"provider": "tencent", "service": "tx_stream_2", "active": False,
                 "finals": 1, "last_final_at": 100.0, "last_error": "",
                 "last_error_at": 0.0, "final_by_service": {},
                 "error_by_service": {"tx_stream_2": {
                     "last_error_at": 200.0, "last_error": "11201",
                     "error_kind": "unauthorized"}}})
    auth = handlers._authorization(state, matrix)
    check("桌面后写不能盖掉更晚的麦克风终句",
          auth.get("tx_stream_2") == "已授权", auth)

    # 5) last_route 成功按时间参与比较。
    state = _auth_state(
        stream_service="",
        desktop={"provider": "tencent", "service": "tx_stream_2", "active": False,
                 "finals": 0, "last_final_at": 0.0, "last_error": "",
                 "last_error_at": 0.0, "final_by_service": {},
                 "error_by_service": {"tx_stream_2": {
                     "last_error_at": 200.0, "last_error": "11201",
                     "error_kind": "unauthorized"}}},
        last_route={"vendor": "tencent", "mode": "stream",
                    "service": "tx_stream_2", "at": 150.0})
    auth = handlers._authorization(state, matrix)
    check("旧 last_route 不能盖掉更晚的错误",
          auth.get("tx_stream_2") == "未授权", auth)
    state["last_route"]["at"] = 250.0
    auth = handlers._authorization(state, matrix)
    check("更晚的 last_route 成功可授权",
          auth.get("tx_stream_2") == "已授权", auth)

    # 6) auto 无法确定服务时只有全局错误，不伪造空 service 条目。
    state = _auth_state(
        stream_service="", stream_last_error="boom",
        stream_last_error_at=100.0,
        stream_error_by_service={})
    auth = handlers._authorization(state, matrix)
    check("auto 未知服务不猜授权条目", auth == {}, auth)


def main() -> int:
    case_mic_supervisor_isolation()
    case_mic_supervisor_shutdown_final()
    case_mic_supervisor_failure_generation()
    case_mic_watch_finally()
    case_mic_fallback_vendor_timing()
    case_desktop_old_session_isolation()
    case_desktop_factory_blocking()
    case_desktop_factory_exception_reconnect()
    case_desktop_stop_final_not_truncated()
    case_desktop_start_stops_old_without_provider()
    case_authorization_evidence()

    if FAILS:
        print("失败：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("M5 生命周期测试通过：会话隔离、收尾、后台建连、授权证据和厂商时序正确")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
