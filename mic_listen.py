"""麦克风监听：Silero VAD 切句 + 语音识别（流式优先，整段兜底）。

识别路由统一走 `lib.asr_matrix` 的能力矩阵：豆包 / 腾讯 / 讯飞有持续流式实现时
边推边出字；讯飞经典听写等只能整段的场景明确回退 `asr_upload.recognize`。
密钥仍从 AstrBot 插件配置读（`lib.stt_creds`），中台不存第二份。
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
from collections import deque

HERE = os.path.dirname(os.path.abspath(__file__))
MODELS = os.path.join(HERE, "models")
EVENTS = os.path.join(HERE, "data", "events.jsonl")
SAMPLE_RATE = 16000
BLOCK_SECONDS = 0.1
#: VAD 判「说完了」要等多少静音。小智那套把服务端 end_window 收到 200ms，
#: 这里同类参数从 0.5 收到 0.22：中位能省 0.28 秒，代价是句中大停顿可能被切段，
#: 切段后会按 mic_merge 合并，不影响语义（2026-11-14 用户要求照此优化）。
MIN_SILENCE = 0.22
MIN_SPEECH = 0.25
#: 切句时往前补的静音（秒）：VAD 切点紧贴第一个字，补一点防吞首字。
HEAD_PAD_SECONDS = 0.25
# 上传识别前在句子头部补的静音（秒）。0.20 是实测下限：再短腾讯会吞首音节，
# 再长没有任何收益，只多传一点字节。
HEAD_PAD = 0.20
#: 流式：说完后再补喂多久的音频（秒），让服务端自己断句。
#: 2026-11-17 实测：豆包 end_window_size=800 时 0.5 秒尾静音没有终句、0.9 秒才返回；
#: 腾讯 0.5 秒已经成功，所以只有豆包加长，采集/VAD 和 800ms 断句窗口本身不改。
STREAM_TAIL = 0.5
STREAM_TAIL_DOUBAO = 0.9
#: 流式在场却迟迟没有终句时，多久补做一次整段识别（秒）。
#: 2026-11-17 实测：讯飞正常终句 2.137 秒，1.6 秒兜底会每句重复识别；
#: 讯飞至少等到 3.2 秒；豆包/腾讯仍保持 1.6 秒。
STREAM_FALLBACK = 1.6
STREAM_FALLBACK_XUNFEI = 3.2
#: 说完多久就发结束包收尾（秒）。豆包要先收到结束包才会把最后一句吐出来；
#: 不发结束包只等，服务端会在约 30 秒后直接踢会话（2026-11-15 实测）。
STREAM_CLOSE_DELAY = 0.5


def _configured_stream_vendor() -> str:
    try:
        from lib import settings

        return str(settings.get("voice.asr_vendor") or "")
    except Exception:  # noqa: BLE001 - 读不到厂商就用通用默认
        return ""


def stream_tail_seconds(vendor: str | None = None) -> float:
    """说完后补喂尾音：豆包 0.9 秒（800ms 断句窗口的实测下限），其它 0.5 秒。"""
    name = str(vendor if vendor is not None else _configured_stream_vendor()).strip().lower()
    return STREAM_TAIL_DOUBAO if name == "doubao" else STREAM_TAIL


def stream_fallback_seconds(vendor: str | None = None) -> float:
    """无终句时整段兜底截止：讯飞 3.2 秒（实测终句 2.137 秒），其它 1.6 秒。"""
    name = str(vendor if vendor is not None else _configured_stream_vendor()).strip().lower()
    return STREAM_FALLBACK_XUNFEI if name == "xunfei" else STREAM_FALLBACK


LAST_BACKEND = {"name": "astrbot"}
LAST_BLOCK = {"at": 0.0}
STOP = {"flag": None}
_THREAD = None

#: 流式识别运行态（2026-11-15 接入）。给 /asr/state 和日志用，不做决策依据。
#: service/engine 记录**实际**建起来的会话，不是设置里的配置；
#: 区分两者才能避免 auto 降级后仍显示「大模型 2.0」。
STREAM_STATE = {
    "enabled": False,   # 设置选了「实时语音识别」且厂商有流式实现
    "name": "",         # 豆包 / 腾讯云 / 讯飞
    "reason": "",       # 不可用时的原因（要能说清，不静默）
    "session": None,    # 当前会话对象
    "active": False,    # 会话已连上且没关
    "finals": 0,        # 收到多少个终句（实际出字证据）
    "partials": 0,      # 收到多少个中间结果（不代表出字成功）
    "last_final_at": 0.0,
    "fallbacks": 0,     # 流式不可用/断流而回落整段的次数
    "sent_bytes": 0,    # 推给服务端的 PCM 字节（按时长计费，能算出花了多少）
    "service": "",      # 实际服务 key（xf_rtasr_llm / tx_stream_generic …）
    "engine": "",       # 实际引擎（腾讯 16k_zh …；其它厂商为空）
    "last_error": "",   # 最近一次真实错误原文（密钥已由厂商模块脱敏）
    "last_error_at": 0.0,
    "last_error_kind": "",      # asr_matrix.error_kind 的原始分类
    "last_error_service": "",   # 这条错误归属的真实服务（auto 未知时为空）
    "error_hint": "",   # 用 asr_matrix.explain 按厂商分类后的提示
    "finals_by_service": {},    # service -> {"last_final_at": ts}
    "errors_by_service": {},    # service -> {"last_error_at": ts, "last_error": raw, "error_kind": kind}
}

#: 会话收尾不能再用 1 秒截断：终句回调可能晚于 1 秒。
STREAM_JOIN_TIMEOUT = 8.0
STATE_LOCK = threading.RLock()
_GENERATION = 0
_RUNTIME = None

#: 腾讯引擎 → 真实服务 key。auto 降级到 16k_zh 时不能还把服务写成 auto。
_TENCENT_SERVICE_BY_ENGINE = {
    "16k_zh_en_2.0": "tx_stream_2",
    "16k_zh_en": "tx_stream_1",
    "8k_zh_large": "tx_stream_1",
    "16k_zh": "tx_stream_generic",
}


def _session_attr(session, name: str, default: str = "") -> str:
    try:
        return str(getattr(session, name, default) or "")
    except Exception:  # noqa: BLE001 - 假会话/异常对象不能把状态读取搞崩
        return default


def _label_session(session, service: str, engine: str = ""):
    """把实际服务和引擎写在会话对象上，/asr/state 从会话读，不靠猜配置。"""
    try:
        session.service = str(service or "")
        session.engine = str(engine or "")
    except Exception:  # noqa: BLE001, S110 - 只用于展示，写不上不影响识别
        pass
    return session


def _tencent_service(engine: str, selected: str) -> str:
    engine = str(engine or "")
    if engine in _TENCENT_SERVICE_BY_ENGINE:
        return _TENCENT_SERVICE_BY_ENGINE[engine]
    selected = str(selected or "")
    return selected if selected not in ("", "auto") else ""


def _xunfei_triple() -> tuple:
    """讯飞一套密钥（APPID / APIKey / APISecret），从插件配置读，不存第二份。"""
    try:
        from lib import stt_creds

        getter = getattr(stt_creds, "get", None)
        if not callable(getter):
            return "", "", ""
        values = tuple(str(getter(name) or "").strip() for name in
                       ("xunfei_app_id", "xunfei_api_key", "xunfei_api_secret"))
    except Exception:  # noqa: BLE001 - 读不到就按缺密钥处理
        return "", "", ""
    return values if all(values) else ("", "", "")


def _explain_error(text: str, vendor: str) -> str:
    """真实错误按厂商解释；认不出来就返回空串，保留原始错误。"""
    try:
        from lib import asr_matrix

        return str(asr_matrix.explain(text, vendor) or "")
    except Exception:  # noqa: BLE001 - 解释失败不影响状态记录
        return ""


def _error_kind(text: str, vendor: str) -> str:
    """原始错误交给矩阵分类；没有这个接口时只记 unknown，绝不靠 explain 猜。"""
    try:
        from lib import asr_matrix

        classifier = getattr(asr_matrix, "error_kind", None)
        if callable(classifier):
            return str(classifier(text, vendor) or "unknown")
    except Exception:  # noqa: BLE001, S110 - 分类失败不能影响识别
        pass
    return "unknown"


def _service_hint(vendor: str, service: str) -> str:
    """启动失败时能确定的服务；auto 且要等厂商标识时返回空，不猜。"""
    service = str(service or "")
    if vendor == "xunfei":
        return "xf_rtasr_llm" if service in ("", "auto", "xf_rtasr_llm") else service
    if vendor == "doubao":
        return "db_stream"
    if vendor == "tencent" and service not in ("", "auto"):
        return service
    return ""


def _join_session(session, timeout: float | None = None) -> None:
    """收尾 join 统一走这里；默认 8 秒，不用 1 秒把终句回调截断。"""
    if session is None:
        return
    try:
        session.join(STREAM_JOIN_TIMEOUT if timeout is None else timeout)
    except TypeError:  # 老假会话/老实现可能不接受 timeout
        session.join()
    except Exception:  # noqa: BLE001, S110 - 关会话失败不影响下一轮
        pass


class _SessionHandle:
    __slots__ = ("engine", "generation", "opening_error", "service", "session")

    def __init__(self, service: str = "", generation=None):
        self.session = None
        self.service = str(service or "")
        self.engine = ""
        self.generation = generation
        self.opening_error = ""


class StreamSupervisor:
    """一条流式会话的完整生命周期：建连、回调归属、收尾和证据。

    回调绑定到具体的 _SessionHandle；旧会话的迟到 error/final 只要不是当前
    handle 就直接丢弃，绝不会 drop 或污染新会话。建新会话前由后台线程先
    stop/join 旧会话，保证两条计费连接不并行。
    """

    def __init__(self, generation=None, printer=print, vendor: str = "",
                 state: dict | None = None):
        self.generation = generation
        self.printer = printer
        self.vendor = str(vendor or "")
        self.state = state if state is not None else STREAM_STATE
        self._lock = threading.RLock()
        self._closed = False
        self._current: _SessionHandle | None = None
        self._opening_handle: _SessionHandle | None = None
        self._retired: list[_SessionHandle] = []
        self._open_thread: threading.Thread | None = None
        self._opening = False
        self._retry_at = 0.0
        self._closing: _SessionHandle | None = None
        self._finals: queue.Queue = queue.Queue()

    def _live(self) -> bool:
        return (not self._closed
                and (self.generation is None or self.generation == _GENERATION))

    @property
    def current(self):
        return self._current

    def current_session(self):
        with self._lock:
            handle = self._current
        if handle is None or handle.session is None:
            return None
        try:
            return None if handle.session.is_closed() else handle.session
        except Exception:  # noqa: BLE001 - 关闭状态读不到就按当前会话用
            return handle.session

    def _state_update(self, **values) -> bool:
        if not self._live():
            return False
        with STATE_LOCK:
            self.state.update(values)
        return True

    def request_open(self, make_session, *, service_hint: str = "", note: str = "",
                     retry_after: float = 15.0, timeout: float = 8.0) -> bool:
        """请求后台建会话；音频线程只调用这个，绝不在这里阻塞。"""
        with self._lock:
            if not self._live():
                return False
            if self._opening:
                return False
            if self._current is not None:
                try:
                    if not self._current.session.is_closed():
                        return False
                except Exception:  # noqa: BLE001, S110 - 状态读不到就当作关闭
                    pass
            if time.time() < self._retry_at:
                return False
            self._opening = True
            self._open_thread = threading.Thread(
                target=self._open_worker,
                args=(make_session, str(service_hint or ""), str(note or ""),
                      timeout, float(retry_after)),
                name="mic-stream-open", daemon=True)
        self._open_thread.start()
        return True

    def _purge_finals(self) -> None:
        while True:
            try:
                self._finals.get_nowait()
            except queue.Empty:
                return

    def _stop_and_join(self, handle: _SessionHandle) -> None:
        session = handle.session
        if session is None:
            return
        try:
            session.stop()
        except Exception:  # noqa: BLE001, S110 - 已经关掉/坏掉的会话
            pass
        _join_session(session)

    def _open_worker(self, make_session, service_hint: str, _note: str,
                     timeout: float, retry_after: float = 15.0) -> None:
        handle = _SessionHandle(service_hint, self.generation)
        try:
            with self._lock:
                if not self._live():
                    return
                old = self._current
                if old is not None:
                    self._current = None
                    self._retired.append(old)
                retired = list(self._retired)
                self._retired.clear()
                self._opening_handle = handle
            # 先完整收掉旧会话，再建新的：两条计费连接不能并行。
            for item in retired:
                self._stop_and_join(item)
            if not self._live():
                return

            def _on_final(text) -> None:
                self._handle_final(handle, text)

            def _on_partial(_text) -> None:
                self._handle_partial(handle)

            def _on_error(error) -> None:
                self._handle_error(handle, str(error or ""))

            session = make_session(
                on_final=_on_final, on_partial=_on_partial, on_error=_on_error,
                log=lambda msg: self.printer(str(msg)), tag="麦克风")
            handle.session = session
            handle.service = _session_attr(session, "service") or handle.service
            handle.engine = _session_attr(session, "engine")
            if not self._live():
                self._stop_and_join(handle)
                return
            session.start(timeout=timeout)

            if handle.opening_error:
                raise RuntimeError(handle.opening_error)
            if session.is_closed():
                raise RuntimeError("会话启动后立即关闭")
            if not self._live():
                self._stop_and_join(handle)
                return
            with self._lock:
                if not self._live():
                    stale = True
                else:
                    stale = False
                    self._purge_finals()
                    self._current = handle
                    self._opening_handle = None
                    self._closing = None
            if stale:
                self._stop_and_join(handle)
                return
            self._state_update(active=True, session=session, reason="",
                               service=handle.service, engine=handle.engine)
            self.printer(f"[麦克风] 流式已连上（{handle.service or handle.engine or '流式'}）")
        except Exception as error:  # noqa: BLE001 - 建连失败要记下原始错误并允许重试
            raw = str(error or "")[:200]
            self._record_error(handle if handle.session is not None else None,
                               raw, handle.service or service_hint, "建会话失败")
            if handle.session is not None:
                self._stop_and_join(handle)
            with self._lock:
                self._retry_at = time.time() + max(0.0, retry_after)
            self.printer(f"[麦克风] 流式不可用，回退整段识别：{raw[:80]}")
        finally:
            with self._lock:
                self._opening = False
                self._opening_handle = None
                self._open_thread = None

    def _record_error(self, handle: _SessionHandle | None, raw: str,
                      service_hint: str = "", reason: str = "服务端报错/连接断开") -> None:
        raw = str(raw or "")[:200]
        service = str((handle.service if handle is not None else "") or service_hint or "")
        kind = _error_kind(raw, self.vendor)
        now = time.time()
        if not self._live():
            return
        with STATE_LOCK:
            values = {
                "last_error": raw, "last_error_at": now,
                "last_error_kind": kind, "last_error_service": service,
                "error_hint": _explain_error(raw, self.vendor),
                "reason": reason, "active": False, "session": None,
            }
            if service:
                values["service"] = service
            else:
                values["service"] = ""
                values["engine"] = ""
            self.state.update(values)
            if service:
                errors = dict(self.state.get("errors_by_service") or {})
                errors[service] = {"last_error_at": now, "last_error": raw,
                                   "error_kind": kind}
                self.state["errors_by_service"] = errors

    def fail_current(self, raw: str, reason: str = "推流失败") -> bool:
        with self._lock:
            handle = self._current
        if handle is None:
            return False
        return self._handle_error(handle, raw)

    def _handle_error(self, handle: _SessionHandle, raw: str) -> bool:
        with self._lock:
            if self._opening_handle is handle and self._current is not handle:
                handle.opening_error = str(raw or "")
                return True
            if self._current is not handle or not self._live():
                return False
            self._current = None
            self._retired.append(handle)
        try:
            handle.session.stop()
        except Exception:  # noqa: BLE001, S110 - 错误会话关不掉就交给 join
            pass
        # 用 handle 自己的服务记录；auto 不同服务不会互相覆盖。
        self._record_error(handle, raw, handle.service)
        self.printer(f"[麦克风] 流式断开：{str(raw)[:100]}")
        return True

    def _handle_final(self, handle: _SessionHandle, text) -> None:
        text = str(text or "").strip()
        if not text:
            return
        with self._lock:
            allowed = (self._current is handle or self._closing is handle)
            live = self._live() or self._closing is handle
        if allowed and live:
            self._finals.put((handle, text, time.time()))

    def _handle_partial(self, handle: _SessionHandle) -> None:
        with self._lock:
            allowed = self._current is handle and self._live()
        if allowed:
            with STATE_LOCK:
                self.state["partials"] = int(self.state.get("partials") or 0) + 1

    def take_finals(self, allow: _SessionHandle | None = None) -> list[tuple]:
        """只接受当前/正在收尾的会话终句；旧会话的迟到终句在这里丢弃。"""
        items: list[tuple] = []
        while True:
            try:
                handle, text, at = self._finals.get_nowait()
            except queue.Empty:
                break
            with self._lock:
                allowed = (self._current is handle or allow is handle
                           or self._closing is handle)
            if not allowed:
                continue
            items.append((handle, text, at))
            self._note_final(handle, text, at)
        return items

    def _note_final(self, handle: _SessionHandle, text: str, at: float) -> None:
        live = self._live() or (
            self._closing is handle
            and (self.generation is None or self.generation == _GENERATION))
        if not live:
            return
        service = str(handle.service or self.state.get("service") or "")
        with STATE_LOCK:
            self.state["finals"] = int(self.state.get("finals") or 0) + 1
            self.state["last_final_at"] = float(at)
            if service:
                finals = dict(self.state.get("finals_by_service") or {})
                finals[service] = {"last_final_at": float(at)}
                self.state["finals_by_service"] = finals
                errors = dict(self.state.get("errors_by_service") or {})
                errors.pop(service, None)
                self.state["errors_by_service"] = errors
            self.state.update({"last_error": "", "last_error_at": 0.0,
                               "last_error_kind": "",
                               "last_error_service": "", "error_hint": "",
                               "reason": ""})

    def stop_current(self, reason: str = "") -> None:
        with self._lock:
            handle = self._current
            if handle is None:
                return
            self._current = None
            self._retired.append(handle)
            self._closing = handle
        try:
            handle.session.stop()
        except Exception:  # noqa: BLE001, S110 - 已经结束的会话
            pass
        self._state_update(active=False, session=None)
        if reason:
            self.printer(f"[麦克风] 流式会话结束：{reason}")

    def cancel(self) -> None:
        with self._lock:
            self._closed = True
            handle = self._current
            self._current = None
            if handle is not None:
                self._retired.append(handle)
                self._closing = handle
        if handle is not None and handle.session is not None:
            try:
                handle.session.stop()
            except Exception:  # noqa: BLE001, S110 - 取消不阻塞
                pass

    def shutdown(self) -> list[tuple]:
        with self._lock:
            live = self._live()
            self._closed = True
            handle = self._current
            closing = handle or self._closing
            self._closing = closing
            if handle is not None:
                self._current = None
            retired = list(self._retired)
            self._retired.clear()
            opener = self._open_thread
        if handle is not None and handle.session is not None:
            try:
                handle.session.stop()
            except Exception:  # noqa: BLE001, S110 - 收尾失败也要继续 join
                pass
            _join_session(handle.session)
        for item in retired:
            self._stop_and_join(item)
        if opener is not None and opener is not threading.current_thread():
            opener.join(STREAM_JOIN_TIMEOUT)
        finals = self.take_finals(allow=closing)
        with self._lock:
            self._closing = None
        if live:
            self._state_update(active=False, session=None)
            with STATE_LOCK:
                self.state["active"] = False
                self.state["session"] = None
        return finals


def stream_available() -> tuple:
    """设置里选了「实时语音识别」且该厂商有流式实现时，返回 (名字, 建会话函数, 说明)。

    2026-11-15：接进麦克风。之前 `voice.asr_mode=stream` 只影响路由显示，
    麦克风其实一直是整段上传——设置页写着「实时语音识别」但没生效。

    凭据仍从 AstrBot 插件配置读（`lib.stt_creds`），中台不自己存密钥。
    讯飞只有 `xf_rtasr_llm` 能持续 PCM；经典 IAT 和听写大模型只能整段，
    选到它们时这里明确返回空并说明已回退整段，不伪造一条流式会话。
    """
    try:
        from lib import settings, stt_creds

        mode = str(settings.get("voice.asr_mode") or "stream").strip()
        if mode != "stream":
            return "", None, "设置里选的是录音文件转写"
        vendor = str(settings.get("voice.asr_vendor") or "").strip()
        if vendor == "doubao":
            key = stt_creds.doubao_key()
            if not key:
                return "", None, "豆包缺 API Key（在 AstrBot 插件设置里填）"

            def _make(**kwargs):
                import asr_doubao_stream

                session = asr_doubao_stream.StreamRecognizer(key, **kwargs)
                return _label_session(session, "db_stream")

            return "豆包", _make, "服务端断句"
        if vendor == "xunfei":
            app_id, api_key, api_secret = _xunfei_triple()
            if not (app_id and api_key and api_secret):
                return "", None, "讯飞缺密钥（APPID / APIKey / APISecret，在 AstrBot 插件设置里填）"
            service = str(settings.get("voice.asr_service") or "auto")
            if service not in ("auto", "xf_rtasr_llm"):
                if service == "xf_iat_classic":
                    return "", None, ("讯飞语音听写（经典）只能整段识别，不能持续流式；"
                                      "已回退整段识别")
                return "", None, f"讯飞服务 {service} 不是持续流式服务；已回退整段识别"

            def _make(**kwargs):
                import asr_xunfei_stream

                session = asr_xunfei_stream.open_stream(
                    "xf_rtasr_llm", app_id, api_key, api_secret, **kwargs)
                # 讯飞这条没有腾讯那种可选 engine；别把服务 key 冒充引擎。
                return _label_session(session, "xf_rtasr_llm")

            return "讯飞", _make, "服务端断句"
        if vendor == "tencent":
            app_id, secret_id, secret_key = stt_creds.tencent_triple()
            if not (app_id and secret_id and secret_key):
                return "", None, "腾讯缺密钥（在 AstrBot 插件设置里填）"

            engine_options = {}
            service = str(settings.get("voice.asr_service") or "auto")
            if service != "auto":
                from asr_upload import ENGINE_BY_SERVICE

                engine = str(ENGINE_BY_SERVICE.get(service) or "")
                if not service.startswith("tx_stream_") or not engine:
                    return "", None, f"所选服务 {service} 不是腾讯流式服务"
                engine_options["engines"] = (engine,)

            def _make(**kwargs):
                import asr_tencent_stream

                session, engine = asr_tencent_stream.open_stream(
                    app_id, secret_id, secret_key, vad_silence_ms=600, max_speak_ms=8000,
                    **engine_options, **kwargs)
                # auto 可能降级到通用引擎；记录真实引擎和它对应的服务。
                return _label_session(session, _tencent_service(engine, service), engine)

            return "腾讯云", _make, "服务端断句"
        return "", None, f"{vendor or '未选厂商'} 没有流式实现"
    except Exception as error:  # noqa: BLE001 - 读不到配置就当不支持流式，回退整段
        return "", None, f"读不到流式配置：{str(error)[:60]}"


def _vad_model() -> str:
    """silero_vad.onnx 的位置：默认 models 目录（旧的自定义路径设置随旧方案一起删了）。"""
    candidate = os.path.join(MODELS, "silero_vad.onnx")
    if os.path.isfile(candidate):
        return candidate
    parent = os.path.join(os.path.dirname(HERE), "models", "silero_vad.onnx")
    return parent if os.path.isfile(parent) else candidate


def build_vad(threshold: float = None, min_speech: float = None,
              min_silence: float = None):
    """Silero VAD：只负责「这句话从哪到哪」，识别交给 AstrBot。"""
    import sherpa_onnx

    config = sherpa_onnx.VadModelConfig()
    config.silero_vad.model = _vad_model()
    config.silero_vad.min_silence_duration = MIN_SILENCE if min_silence is None else float(min_silence)
    config.silero_vad.min_speech_duration = MIN_SPEECH if min_speech is None else float(min_speech)
    if threshold is not None:
        config.silero_vad.threshold = float(threshold)
    config.sample_rate = SAMPLE_RATE
    return sherpa_onnx.VoiceActivityDetector(config, buffer_size_in_seconds=30)


class UploadRecognizer:
    """整段上传识别器：接口和以前 sherpa 的识别器保持一样，调用方不用改。"""

    name = "AstrBot 提供商（整段上传）"

    def transcribe_samples(self, samples) -> str:
        import asr_upload

        return asr_upload.recognize(samples)


def build_recognizer(backend: str = "") -> UploadRecognizer:
    """建识别器；AstrBot 里没有可用提供商时抛 RuntimeError（调用方据此报错/等配置）。"""
    import asr_upload

    label = asr_upload.provider_label()
    if label.startswith("没有可用"):
        raise RuntimeError("AstrBot 里没有可用的语音识别提供商")
    LAST_BACKEND["name"] = label
    return UploadRecognizer()


def transcribe(recognizer, samples) -> str:
    return (recognizer.transcribe_samples(samples) or "").strip()


# 2026-11-13：实时电平（给设置页显示「有声音/无声音」用）
LAST_LEVEL = {"value": 0.0, "at": 0.0}


def runtime_state() -> dict:
    """给界面看的真实状态：用哪个后端 + 这套配置到底能不能识别。

    2026-11-11：以前只报 backend，缺密钥时 /asr/state 还是 ok:true，
    实装那次切成腾讯却没填密钥，31 句话全部静默失败，界面上一点提示都没有。
    """
    # 2026-11-14：这两个字段以前是写死的 False，从来没被更新过——界面显示「不是流式」，
    # 实际在跑什么只能靠翻日志猜（排查豆包超时时绕了很久）。现在按真实配置和自检结果算。
    info = {"backend": str(LAST_BACKEND.get("name") or ""),
            "stream_requested": False, "stream_ready": False,
            "stream_available": False,
            "level": round(float(LAST_LEVEL.get("value") or 0.0), 4),
            "level_age": round(max(0.0, time.time() - float(LAST_LEVEL.get("at") or 0.0)), 2)}
    try:
        import asr_upload

        check = asr_upload.validate()
    except Exception as error:  # noqa: BLE001 - 自检失败也要把原因带给界面
        check = {"ok": False, "reason": str(error)[:60]}
    info["ok"] = bool(check.get("ok"))
    info["reason"] = str(check.get("reason") or "")
    # 2026-11-14：设置里选了三层路由时，界面要显示真正在用的厂商/服务，
    # 否则会出现「显示豆包、实际走讯飞」这种对不上的情况。
    try:
        from lib import asr_matrix, settings as _st

        vendor = str(_st.get("voice.asr_vendor") or "")
        if vendor:
            mode = str(_st.get("voice.asr_mode") or "stream")
            service = str(_st.get("voice.asr_service") or "auto")
            info["route"] = asr_matrix.summary(mode, vendor, service)
            info["backend"] = asr_matrix.vendor_label(vendor)
            # 请求了流式 = 设置选了 stream；available/ready = 配置和协议稳定可用；
            # 当前连接状态看 stream_active，不能每句开关都让 ready 抖动。
            info["stream_requested"] = (mode == "stream")
            _name, _make, _note = stream_available()
            info["stream_available"] = bool(mode == "stream" and _make)
            info["stream_name"] = str(_name or "")
            if mode == "stream" and not _make:
                info["stream_reason"] = str(_note or "")
                info["stream_hint"] = f"选了流式但用不了（{_note}），会回退整段识别"
    except Exception as error:  # noqa: BLE001 - 读不到就保持原样
        info["route_error"] = str(error)[:60]
    # 2026-11-15：把流式会话的真实状态带出去，界面和排障都看这里。
    # 2026-11-17 M5：service/engine/partials/last_error 都是实际会话记录，
    # 不是配置；final 才是出字证据，建连本身不算账号授权。
    session = STREAM_STATE.get("session")
    active = bool(STREAM_STATE["active"])
    if session is not None:
        try:
            active = active and not session.is_closed()
        except Exception:  # noqa: BLE001, S110 - 读不到关闭状态就按标记值走
            pass
    info["stream_active"] = active
    # stream_ready 恢复「配置/协议可用」的稳定含义；当前连接看 stream_active。
    info["stream_ready"] = bool(info.get("stream_available"))
    info["stream_finals"] = int(STREAM_STATE["finals"])
    info["stream_partials"] = int(STREAM_STATE.get("partials") or 0)
    info["stream_service"] = str(STREAM_STATE.get("service") or "")
    info["stream_engine"] = str(STREAM_STATE.get("engine") or "")
    info["stream_last_error"] = str(STREAM_STATE.get("last_error") or "")
    info["stream_last_error_hint"] = str(STREAM_STATE.get("error_hint") or "")
    info["stream_final_at"] = float(STREAM_STATE.get("last_final_at") or 0.0)
    info["stream_last_final_at"] = info["stream_final_at"]
    info["stream_last_error_at"] = float(STREAM_STATE.get("last_error_at") or 0.0)
    info["stream_last_error_kind"] = str(STREAM_STATE.get("last_error_kind") or "")
    info["stream_last_error_service"] = str(
        STREAM_STATE.get("last_error_service") or "")
    finals_by_service = dict(STREAM_STATE.get("finals_by_service") or {})
    errors_by_service = dict(STREAM_STATE.get("errors_by_service") or {})
    info["stream_final_by_service"] = finals_by_service
    info["stream_error_by_service"] = errors_by_service
    info["stream_final_at_by_service"] = {
        key: float(value.get("last_final_at") or 0.0)
        if isinstance(value, dict) else float(value or 0.0)
        for key, value in finals_by_service.items()}
    info["stream_error_at_by_service"] = {
        key: float(value.get("last_error_at") or 0.0)
        if isinstance(value, dict) else float(value or 0.0)
        for key, value in errors_by_service.items()}
    info.setdefault("stream_name", str(STREAM_STATE["name"] or ""))
    info.setdefault("stream_reason", str(STREAM_STATE["reason"] or ""))
    return info


def emit(text: str, nickname: str = "主播") -> None:
    record = {"type": "mic", "nickname": nickname, "text": text, "ts": time.time()}
    os.makedirs(os.path.dirname(EVENTS), exist_ok=True)
    with open(EVENTS, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"[麦克风] {nickname}: {text}", flush=True)


def _mic_setting(name: str, cfg: dict, default: float) -> float:
    """VAD/合并参数：先读设置注册表，读不到再用旧 config.json。"""
    try:
        from lib import settings

        return float(settings.get("voice." + name))
    except Exception:  # noqa: BLE001 - 读不到就用配置/默认
        try:
            return float(cfg.get(name, default))
        except (TypeError, ValueError):
            return default


def watch(is_busy, printer=print, on_barge=None, stop_event=None,
          generation=None) -> None:
    """读麦克风：VAD 切句 → AstrBot 整段识别 → 写 events.jsonl。"""
    global _RUNTIME
    import numpy as np
    import sounddevice as sd

    if generation is None:
        generation = _GENERATION
    stop_flag = stop_event if stop_event is not None else STOP.get("flag")
    recognizer = None
    try:
        recognizer = build_recognizer()
        printer(f"[麦克风] 识别器就绪：{LAST_BACKEND['name']}")
    except RuntimeError as error:
        printer(f"[麦克风] 识别器没建成：{str(error)[:80]}，先只跑 VAD，等设置好了自动接上")

    import config as _config

    cfg = _config.load()
    silence_seconds = _mic_setting("mic_silence", cfg, MIN_SILENCE)
    merge_seconds = _mic_setting("mic_merge", cfg, 0.9)
    vad_threshold = _mic_setting("mic_vad_threshold", cfg, 0.5)
    vad_min_speech = _mic_setting("mic_vad_min_speech", cfg, MIN_SPEECH)

    vad = build_vad(threshold=vad_threshold, min_speech=vad_min_speech,
                    min_silence=silence_seconds)
    blocksize = int(SAMPLE_RATE * BLOCK_SECONDS)

    # 识别提前开工：把 DNS 和 TLS 握手先做掉，第一句真话不用再付建连成本。
    # 注意别用「发一句静音去识别」的做法：豆包对 0.3 秒音频会 submit 通过、
    # query 一直转圈直到超时（2026-11-14 实测），预热反倒把开麦拖慢。
    if recognizer is not None:
        try:
            import asr_upload as _asr

            host = _asr.warmup_host()
            if host:
                import socket
                import ssl

                _t0 = time.perf_counter()
                with (socket.create_connection((host, 443), timeout=2.0) as _sock,
                      ssl.create_default_context().wrap_socket(
                          _sock, server_hostname=host)):
                    pass
                printer(f"[麦克风] 识别预热完成 {1000 * (time.perf_counter() - _t0):.0f} ms（{host}）")
        except Exception as error:  # noqa: BLE001 - 预热失败不影响正常识别
            printer(f"[麦克风] 识别预热失败（不影响使用）：{str(error)[:60]}")

    loud_blocks = 0
    last_barge = 0.0
    pending = ""
    pending_at = 0.0
    total_samples = 0
    # 「说完 → 出字」的起点：VAD 判定句末要等够静音，所以这句话真正说完的时刻
    # 是「现在 - 静音阈值」。记下来才能把整条延迟拆开看（静音 + 识别 + 合并）。
    pending_started = 0.0
    last_cost = 0.0
    next_retry = 0.0

    # ---- 流式识别（2026-11-15 接入；整条是旁路，出任何问题都回退整段）----
    # 只在设置选「实时语音识别」且该厂商有流式实现时启用。
    stream_name, make_session, stream_note = stream_available()
    try:
        from lib import settings as _stream_settings

        stream_vendor = str(_stream_settings.get("voice.asr_vendor") or "")
        stream_service = str(_stream_settings.get("voice.asr_service") or "auto")
    except Exception:  # noqa: BLE001 - 只是错误分类用，读不到就保留原文
        stream_vendor = ""
        stream_service = "auto"
    tail_seconds = stream_tail_seconds(stream_vendor)
    fallback_seconds = stream_fallback_seconds(stream_vendor)
    stream_service_hint = _service_hint(stream_vendor, stream_service)
    supervisor = StreamSupervisor(
        generation=generation, printer=printer, vendor=stream_vendor)
    if generation is None or generation == _GENERATION:
        _RUNTIME = supervisor
        # 新一轮监听就是一轮新的证据：旧会话的终句/错误不能拿来给新配置授权。
        with STATE_LOCK:
            STREAM_STATE.update({
                "enabled": bool(make_session), "name": str(stream_name or ""),
                "reason": "" if make_session else str(stream_note or ""),
                "session": None, "active": False, "finals": 0, "partials": 0,
                "last_final_at": 0.0, "fallbacks": 0, "sent_bytes": 0,
                "service": "", "engine": "", "last_error": "", "error_hint": "",
                "last_error_at": 0.0, "last_error_kind": "", "last_error_service": "",
                "finals_by_service": {}, "errors_by_service": {},
            })
    if make_session:
        printer(f"[麦克风] 流式识别可用：{stream_name}（{stream_note}）")
    else:
        printer(f"[麦克风] 流式不可用，走整段识别：{stream_note}")
    last_speech_at = 0.0       # 最后一块「有人在说话」的时刻
    feed_until = 0.0           # 说完后再补喂一小段，让服务端自己断句
    last_src = "整段"          # 最近一句话是哪个来源出的字
    last_pad = HEAD_PAD        # 最近一次识别补了多少静音（写进「说完→出字」）
    last_final_speech_at = 0.0  # 最近一条流式终句覆盖到的「人声时刻」
    recent_texts: deque = deque(maxlen=3)  # 最近真正出过的几句，防两条路重复出字
    speaking_prev = False      # 上一块是不是人声（用来判「刚开口」）
    # 预滚：VAD 的 is_speech_detected 要攒够 min_speech(0.25s) 才为真，直接推流会吞掉
    # 第一个字。留最近 0.8 秒，开口时补喂（2026-11-15）。
    recent_blocks: deque = deque(maxlen=8)
    # 建连期间攒下的音频：握手要 0.3~1 秒，这段不能丢，建好后一次补推
    pending_feed: deque = deque(maxlen=30)
    send_preroll = True
    # 兜底：流式在场但迟迟没有终句时，按厂商截止补做一次整段识别
    # （讯飞 3.2 秒，豆包/腾讯 1.6 秒；建连中也不提前抢跑）
    held = {"audio": None, "speech_end": 0.0, "deadline": 0.0, "finals_at": 0}

    def absorb(text: str, speech_end: float, source: str) -> None:
        """吸收一句识别结果进 pending。合并规则和以前完全一样，只是两条路共用。"""
        nonlocal pending, pending_at, pending_started, last_src
        text = (text or "").strip()
        if not text:
            return
        # 两条路可能把同一段话各出一次（流式按服务端断句、整段按 VAD 段），
        # 刚出过的内容再出一次就是重复回复，这里直接丢掉（2026-11-15 实测踩到）
        for done in recent_texts:
            if text in done or done in text:
                printer(f"[麦克风] 重复出字已丢弃（{source}）：{text[:20]}")
                return
        last_src = source
        if not (pending and (text in pending or pending in text)):
            if not pending:
                pending_started = speech_end
            pending = (pending + "，" + text) if pending else text
        pending_at = time.time()

    def barge_once() -> None:
        nonlocal last_barge
        if not callable(on_barge):
            return
        now = time.time()
        if now - last_barge < 3.0:
            return
        try:
            on_barge()
        except Exception as error:  # noqa: BLE001 - 抢话失败不影响继续听
            printer(f"[麦克风] 抢话失败：{error}")
        last_barge = now

    def flush_pending(force: bool = False) -> None:
        """把 pending 合并后 emit；退出时 force=True，不能因为没等满 merge 就丢掉。"""
        nonlocal pending, pending_at, pending_started
        if not pending:
            return
        if not force and time.time() - pending_at < merge_seconds:
            return
        cleaned = pending.strip("，。 ")
        parts = [part for part in cleaned.split("，") if part]
        kept = []
        for part in parts:
            if kept and (part == kept[-1] or part in kept[-1] or kept[-1] in part):
                continue
            kept.append(part)
        cleaned = "，".join(kept)
        if len(cleaned) >= 2 or any(ch.isdigit() or ch.isalpha() for ch in cleaned):
            spent = (time.time() - pending_started) if pending_started else 0.0
            if last_src == "流式":
                detail = (f"识别 流式（终句延迟 "
                          f"{max(0.0, STREAM_STATE['last_final_at'] - last_speech_at):.2f}s）")
            else:
                detail = f"识别 {last_cost:.0f} ms + 补静音 {last_pad:.2f}s"
            printer(f"[麦克风] 说完→出字 {spent:.2f} 秒（静音 {silence_seconds:.2f}s"
                    f" + {detail} + 合并 {merge_seconds:.2f}s｜来源={last_src}）")
            emit(cleaned)
            recent_texts.append(cleaned)
        else:
            printer(f"[麦克风] 丢弃过短片段：{pending!r}")
        pending = ""
        pending_at = 0.0
        pending_started = 0.0

    # 2026-11-12：设置里选了麦克风就录那一支。以前这里不传 device，
    # 永远录系统默认设备，所以设置页做下拉也没用（假开关）。
    # 按名字传字符串：插拔后设备序号会变，名字相对稳定。
    from lib import settings as _settings

    try:
        wanted = str(_settings.get("mic.device") or "").strip()
    except Exception as error:  # noqa: BLE001 - 读不到设置就当没选，但要说出来
        printer(f"[麦克风] 读不到麦克风设备设置：{error}")
        wanted = ""
    try:
        stream = sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                   blocksize=blocksize, device=wanted or None)
    except Exception as error:  # noqa: BLE001 - 选错设备要能退回默认，不能整个哑掉
        printer(f"[麦克风] 打不开设备「{wanted}」，退回系统默认：{error}")
        stream = sd.RawInputStream(samplerate=SAMPLE_RATE, channels=1, dtype="int16",
                                   blocksize=blocksize)
    # 不在开麦时就建连：豆包会话约 30 秒收不到音频包就会被服务端踢掉
    # （2026-11-15 实测），挂在空闲上只会留下一堆死会话。改成开口时按需建。
    try:
        with stream as mic:
            while True:
                if stop_flag is not None and stop_flag.is_set():
                    break
                if generation is not None and generation != _GENERATION:
                    break
                # VAD 参数热切换
                new_silence = _mic_setting("mic_silence", cfg, MIN_SILENCE)
                new_merge = _mic_setting("mic_merge", cfg, 0.9)
                new_threshold = _mic_setting("mic_vad_threshold", cfg, 0.5)
                new_min_speech = _mic_setting("mic_vad_min_speech", cfg, MIN_SPEECH)
                if (new_silence, new_merge, new_threshold, new_min_speech) != (
                        silence_seconds, merge_seconds, vad_threshold, vad_min_speech):
                    silence_seconds = new_silence
                    merge_seconds = new_merge
                    vad_threshold = new_threshold
                    vad_min_speech = new_min_speech
                    vad = build_vad(threshold=vad_threshold, min_speech=vad_min_speech,
                                    min_silence=silence_seconds)
                    printer("[麦克风] VAD 参数已热更新")

                data, _overflow = mic.read(blocksize)
                samples = np.frombuffer(bytes(data), dtype=np.int16).astype(np.float32) / 32768.0
                total_samples += len(samples)
                level = float(np.abs(samples).mean())
                LAST_BLOCK["at"] = time.time()
                LAST_LEVEL["value"] = level
                LAST_LEVEL["at"] = time.time()

                busy_now = bool(is_busy())
                if busy_now:
                    now = time.time()
                    if level > 0.02:
                        loud_blocks += 1
                        # 电平够响先把播报按住（0.6 秒），识别出字后再正式抢话
                        if (loud_blocks >= 6 and callable(on_barge)
                                and now - last_barge >= 3.0):
                            try:
                                on_barge()
                            except Exception as error:  # noqa: BLE001
                                printer(f"[麦克风] 抢话失败：{error}")
                            last_barge = now
                            loud_blocks = 0
                    else:
                        loud_blocks = 0
                else:
                    loud_blocks = 0

                # 识别器没建好（AstrBot 提供商被删/没 key）：每 10 秒重试一次，不用重开麦克风
                if recognizer is None and time.time() >= next_retry:
                    next_retry = time.time() + 10.0
                    try:
                        recognizer = build_recognizer()
                        printer(f"[麦克风] 识别器接上了：{LAST_BACKEND['name']}")
                    except RuntimeError:
                        pass

                # 先把流式终句搬进来：supervisor 只放行当前/正在收尾的会话，
                # 旧会话迟到的终句在这里被丢弃，不会进入新会话的 pending。
                for _handle, _text, _at in supervisor.take_finals():
                    # 终句到达时刻≈它覆盖到的人声末尾（实测差 13~93ms）
                    last_final_speech_at = _at
                    # 主播在说话时出字才抢话：整段那条路的抢话在识别返回后做，
                    # 流式的字是异步到的，得在这里补一次（2026-11-15）
                    if bool(is_busy()):
                        barge_once()
                    absorb(_text, last_speech_at or _at, "流式")
                    printer(f"[麦克风] 流式终句 {_text}（距最后一块人声 "
                            f"{max(0.0, _at - (last_speech_at or _at)) * 1000:.0f} ms）")

                # 兜底：流式推了音频但迟迟不出终句，把这段补做一次整段识别（只做一次）
                _due = held["audio"] is not None and time.time() >= held["deadline"]
                if _due and STREAM_STATE["finals"] == held["finals_at"] and recognizer is not None:
                    try:
                        _bt = transcribe(recognizer, held["audio"])
                        last_pad = HEAD_PAD
                        absorb(_bt, held["speech_end"], "整段兜底")
                        if _bt:
                            printer(f"[麦克风] 流式没出终句，这段补整段：{_bt[:20]}")
                    except Exception as error:  # noqa: BLE001 - 兜底失败别打断监听
                        printer(f"[麦克风] 兜底整段识别失败：{str(error)[:60]}")
                if _due:
                    held["audio"] = None

                vad.accept_waveform(samples)
                # 流式：只在「有人在说话」时推音频（按时长计费，静音不送），
                # 说完再补一小段让服务端断句。VAD 的切句逻辑不受影响，照旧跑。
                now_ts = time.time()
                recent_blocks.append(bytes(data))
                speaking = bool(vad.is_speech_detected())
                just_started = speaking and not speaking_prev
                speaking_prev = speaking
                if speaking:
                    last_speech_at = now_ts
                    feed_until = now_ts + tail_seconds
                if make_session and (speaking or now_ts <= feed_until):
                    live_session = supervisor.current_session()
                    if live_session is not None:
                        try:
                            _chunks = list(pending_feed)
                            pending_feed.clear()
                            if send_preroll:
                                # 开口那一下：先补预滚的 0.8 秒，再推建连期间攒下的
                                _chunks = list(recent_blocks) + _chunks
                                send_preroll = False
                            if not _chunks:
                                _chunks.append(bytes(data))
                            for _blk in _chunks:
                                live_session.feed(_blk)
                                STREAM_STATE["sent_bytes"] += len(_blk)
                        except Exception as error:  # noqa: BLE001 - 推流失败就回退整段
                            printer(f"[麦克风] 流式推流失败，回退整段：{str(error)[:60]}")
                            supervisor.fail_current(str(error), "推流失败")
                    elif speaking:
                        # 会话还没建好：先攒着，别阻塞音频循环（阻塞会丢更多字）。
                        # 工厂/start 在 supervisor 的后台线程里跑，这里只请求一次。
                        pending_feed.append(bytes(data))
                        if just_started:
                            send_preroll = True
                        supervisor.request_open(
                            make_session, service_hint=stream_service_hint,
                            note=stream_note)
                # 说完就收尾：发结束包让服务端把最后一句吐出来。
                # 以前不发、只等终句，服务端一直等到 30 秒超时才把这个会话踢掉，
                # 结果一条终句都没有（2026-11-15 23:58 实测）。
                if (supervisor.current_session() is not None and not speaking
                        and now_ts > feed_until + STREAM_CLOSE_DELAY):
                    supervisor.stop_current("这一句说完了")
                while not vad.empty():
                    segment = vad.front
                    audio = np.array(segment.samples, dtype=np.float32, copy=True)
                    vad.pop()
                    speech_end = time.time() - float(silence_seconds)
                    if recognizer is None:
                        continue
                    # 首尾补静音，别把首字/收尾切掉。头部 0.2 秒是实测值：
                    # VAD 切出来的音频开头紧贴第一个字，腾讯云一句话识别会吞掉首音节
                    # （「我不接」听成「不接」、「屏幕测试」听成「你们测试」），
                    # 补到 0.20 秒后同一批 10 句里 3 处丢首字全部修好；0.35 秒无额外收益。
                    # 2026-11-14：试过「拼最近 0.25 秒真实音频」防吞首字，结果 VAD 段的
                    # 起点比我们算的更早，拼上去等于把开头音节说两遍（实测「准准确」「一一只」）。
                    # 回退成固定补静音：同样能防吞字，且不会重复。
                    head = np.zeros(int(HEAD_PAD * SAMPLE_RATE), dtype=np.float32)
                    tail = np.zeros(int(0.1 * SAMPLE_RATE), dtype=np.float32)
                    audio = np.concatenate([head, audio, tail])
                    preroll = head
                    # 流式健康：这段音频已经边推边识别过，终句会从 finals 进来。
                    # 不能再整段上传，否则同一句话出两遍（2026-11-15）。
                    # 这段音频里已经有流式出的字，就别整段再补一遍。
                    # VAD 段可能长达十几秒，段内往往已经出过好几条终句；
                    # 只比「段尾」会漏判，这里按段起点比（2026-11-15 实测重复出字）。
                    _seg_len = max(0.0, len(audio) / SAMPLE_RATE - HEAD_PAD - 0.1)
                    if last_final_speech_at >= (speech_end - _seg_len):
                        continue
                    # 讯飞实测终句 2.137 秒：即使会话还在建连，也不能用
                    # 通用 1.6 秒抢跑；到它自己的截止仍无终句才整段兜底。
                    # 豆包/腾讯沿用原来的行为（有活跃会话才进入 1.6 秒兜底等待）。
                    hold_fallback = make_session and (
                        supervisor.current_session() is not None
                        or str(stream_vendor).strip().lower() == "xunfei")
                    if hold_fallback:
                        held.update({"audio": audio, "speech_end": speech_end,
                                     "deadline": time.time() + fallback_seconds,
                                     "finals_at": STREAM_STATE["finals"]})
                        continue
                    started = time.perf_counter()
                    try:
                        text = transcribe(recognizer, audio)
                    except Exception as error:  # noqa: BLE001 - 识别失败不打断监听
                        # 豆包偶发超时（实测 1635 次成功里 58 次超时，约 3.4%）：重试一次，
                        # 重试后失败率约 0.1%，比直接丢掉这句话好。
                        printer(f"[麦克风] 识别失败，重试一次：{str(error)[:60]}")
                        try:
                            text = transcribe(recognizer, audio)
                        except Exception as retry_error:  # noqa: BLE001
                            printer(f"[麦克风] 重试仍失败：{str(retry_error)[:80]}")
                            continue
                    cost = (time.perf_counter() - started) * 1000
                    last_cost = cost
                    if cost > 800:
                        printer(f"[麦克风] 整段识别 {cost:.0f} ms（{len(audio) / SAMPLE_RATE:.1f} 秒音频）")
                    if not text:
                        continue
                    if busy_now:
                        barge_once()
                    last_pad = len(preroll) / SAMPLE_RATE
                    absorb(text, speech_end, "整段")

                flush_pending()

    finally:
        leftovers = []
        try:
            leftovers = supervisor.shutdown()
        except Exception as error:  # noqa: BLE001 - 收尾失败也要 flush 已有文字
            printer(f"[麦克风] 关闭流式会话失败：{str(error)[:60]}")
        for _handle, _text, _at in leftovers:
            last_final_speech_at = _at
            absorb(_text, last_speech_at or _at, "流式")
        flush_pending(force=True)
        if _RUNTIME is supervisor:
            _RUNTIME = None


def last_block_age() -> float:
    """距离最后一次拿到麦克风音频有多少秒；0 表示还没开始。"""
    at = LAST_BLOCK.get("at") or 0.0
    return (time.time() - at) if at else 0.0


def stop() -> None:
    """停掉麦克风线程：先让 generation 失效，再 join 旧线程和会话。"""
    global _THREAD, _GENERATION, _RUNTIME

    flag = STOP.get("flag")
    if flag is not None:
        flag.set()
    STOP["flag"] = None
    runtime = _RUNTIME
    _RUNTIME = None
    if runtime is not None:
        runtime.cancel()
    thread = _THREAD
    _THREAD = None
    if thread is not None and thread is not threading.current_thread():
        # 旧线程仍用旧 generation 收尾（能消费终句），join 完再作废旧代。
        thread.join(STREAM_JOIN_TIMEOUT)
    _GENERATION += 1
    with STATE_LOCK:
        STREAM_STATE["active"] = False
        STREAM_STATE["session"] = None


def start(is_busy, printer=print, on_barge=None) -> None:
    """拉起麦克风线程；重复调用先停旧的，避免抢同一个输入设备。"""
    global _THREAD, _GENERATION

    stop()
    _GENERATION += 1
    flag = threading.Event()
    STOP["flag"] = flag
    _THREAD = threading.Thread(
        target=watch, args=(is_busy, printer, on_barge, flag),
        name="mic-listen", daemon=True)
    _THREAD.start()
