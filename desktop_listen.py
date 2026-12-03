"""听电脑自己的声音（WASAPI 回环），和麦克风分成两路，绝不混成一回事。

麦克风那路是主播说话，会触发回复；这一路只是背景声音，写进状态里供对话参考，
不会冒充主播发言。

2026-11-12 用户决定：**只听系统默认扬声器的全部声音**，不做分轨、不做指定设备
（分轨那条路要「把某个应用的声音搬进虚拟线里」，用户自己就听不见了；等物理声卡到位再谈）。
所以这里没有设备选择、没有「指定设备」，只有一段默认扬声器回环。
"""

from __future__ import annotations

import queue
import threading
import time
from collections import deque

STATE = {"text": "", "at": 0.0, "app": ""}   # app：正在放的应用名，连上时写

#: 电脑声音的运行态（给 /asr/state 用）。ready=配置/协议可用，active=此刻真有会话；
#: service/engine 是实际值，不是设置页里的配置。
STREAM_STATE = {
    "ready": False, "active": False, "name": "", "service": "", "engine": "",
    "finals": 0, "partials": 0, "reason": "", "last_error": "",
    "last_error_hint": "", "last_final_at": 0.0, "provider": "",
    "last_error_at": 0.0, "last_error_kind": "", "last_error_service": "",
    "finals_by_service": {}, "errors_by_service": {},
}

STREAM_JOIN_TIMEOUT = 8.0
STATE_LOCK = threading.RLock()
_THREAD = None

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
    """实际服务和引擎写在会话对象上，/asr/state 从会话读，不靠猜配置。"""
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
    try:
        from lib import asr_matrix

        return str(asr_matrix.explain(text, vendor) or "")
    except Exception:  # noqa: BLE001 - 解释失败不影响状态记录
        return ""


def _error_kind(text: str, vendor: str) -> str:
    try:
        from lib import asr_matrix

        classifier = getattr(asr_matrix, "error_kind", None)
        if callable(classifier):
            return str(classifier(text, vendor) or "unknown")
    except Exception:  # noqa: BLE001, S110 - 分类失败不能影响识别
        pass
    return "unknown"


def _service_hint(vendor: str, service: str) -> str:
    service = str(service or "")
    if vendor == "xunfei":
        return "xf_rtasr_llm" if service in ("", "auto", "xf_rtasr_llm") else service
    if vendor == "doubao":
        return "db_stream"
    if vendor == "tencent" and service not in ("", "auto"):
        return service
    return ""


def _join_session(session, timeout: float | None = None) -> None:
    if session is None:
        return
    try:
        session.join(STREAM_JOIN_TIMEOUT if timeout is None else timeout)
    except TypeError:
        session.join()
    except Exception:  # noqa: BLE001, S110 - 关会话失败不影响下一轮
        pass


def _note_factory(name: str, make, note: str) -> None:
    """把「配置/协议是否可用」写进运行态；这不等于会话已连上。"""
    with STATE_LOCK:
        STREAM_STATE.update({
            "ready": bool(make), "name": str(name or ""),
            "reason": "" if make else str(note or ""),
        })


def runtime_state() -> dict:
    """给 /asr/state 的桌面运行态；只读本模块内存，不碰设备/网络。"""
    state = dict(STREAM_STATE)
    state["final_at_by_service"] = {
        key: float(value.get("last_final_at") or 0.0)
        if isinstance(value, dict) else float(value or 0.0)
        for key, value in (state.get("finals_by_service") or {}).items()}
    state["error_at_by_service"] = {
        key: float(value.get("last_error_at") or 0.0)
        if isinstance(value, dict) else float(value or 0.0)
        for key, value in (state.get("errors_by_service") or {}).items()}
    return state


def _configured_service_hint() -> str:
    try:
        from lib import settings

        vendor = str(settings.get("desktop.asr_vendor") or "").strip()
        service = str(settings.get("desktop.asr_service") or "auto")
        return _service_hint(vendor, service)
    except Exception:  # noqa: BLE001 - 只是启动失败归属用
        return ""


class DesktopConnector:
    """电脑声音的后台建连器：工厂探测/start 不在音频主循环里跑。

    音频主循环只取 current_session() 喂块；工厂阻塞时 blocks 有界队列照常
    保留最新音频。回调绑定到具体 session：旧 session 的迟到 final/error
    不能覆盖新 STATE/active。
    """

    def __init__(self, epoch=None, printer=print, factory=None, on_final=None):
        self.epoch = epoch
        self.printer = printer
        self.factory = factory or _stream_factory
        self.on_final = on_final or (lambda _text, _at: None)
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._current = None
        self._retired: list = []
        self._name = ""
        self._note = ""
        self._ready = False
        self._make = None
        self._wake = threading.Event()

    def _epoch_ok(self) -> bool:
        return self.epoch is None or self.epoch == EPOCH["n"]

    def _live(self) -> bool:
        return not self._stop.is_set() and not STOP.is_set() and self._epoch_ok()

    def _state_update(self, **values) -> None:
        if not self._live():
            return
        with STATE_LOCK:
            STREAM_STATE.update(values)

    def _record_error(self, raw: str, service: str = "", reason="建连失败") -> None:
        raw = str(raw or "").strip()[:200] or "unknown"
        if not self._live():
            return
        try:
            from lib import asr_matrix

            vendor = str(STREAM_STATE.get("provider") or "")
            classifier = getattr(asr_matrix, "error_kind", None)
            kind = str(classifier(raw, vendor) or "unknown") if callable(classifier) else "unknown"
        except Exception:  # noqa: BLE001 - 分类失败只记 unknown
            kind = "unknown"
        now = time.time()
        service = str(service or "")
        with STATE_LOCK:
            STREAM_STATE.update({
                "last_error": raw, "last_error_at": now,
                "last_error_kind": kind, "last_error_service": service,
                "last_error_hint": _explain_error(
                    raw, STREAM_STATE.get("provider") or ""),
                "reason": reason, "active": False,
            })
            if service:
                STREAM_STATE["service"] = service
                errors = dict(STREAM_STATE.get("errors_by_service") or {})
                errors[service] = {"last_error_at": now, "last_error": raw,
                                   "error_kind": kind}
                STREAM_STATE["errors_by_service"] = errors
            else:
                STREAM_STATE["service"] = ""
                STREAM_STATE["engine"] = ""

    def _stop_and_join(self, handle) -> None:
        session = handle.get("session") if isinstance(handle, dict) else None
        if session is None:
            return
        try:
            session.stop()
        except Exception:  # noqa: BLE001, S110 - 已失败的会话
            pass
        _join_session(session)

    def _cleanup_retired(self) -> None:
        with self.lock:
            retired = list(self._retired)
            self._retired.clear()
        for handle in retired:
            self._stop_and_join(handle)

    def start(self) -> None:
        with self.lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._thread = threading.Thread(target=self._run, name="desktop-connect",
                                            daemon=True)
        self._thread.start()

    def request_connect(self) -> None:
        """音频主循环发现有人在出声：叫后台建连；静音不会白开计费会话。"""
        self._wake.set()

    def current_session(self):
        with self.lock:
            handle = self._current
        if not handle:
            return None
        session = handle.get("session")
        try:
            return None if session is None or session.is_closed() else session
        except Exception:  # noqa: BLE001
            return session

    def _handle_final(self, handle, text) -> None:
        text = str(text or "").strip()
        if not text or not self._epoch_ok():
            return
        with self.lock:
            if self._current is not handle:
                return
        now = time.time()
        service = str(handle.get("service") or "")
        with STATE_LOCK:
            STREAM_STATE["finals"] = int(STREAM_STATE.get("finals") or 0) + 1
            STREAM_STATE["last_final_at"] = now
            if service:
                finals = dict(STREAM_STATE.get("finals_by_service") or {})
                finals[service] = {"last_final_at": now}
                STREAM_STATE["finals_by_service"] = finals
                errors = dict(STREAM_STATE.get("errors_by_service") or {})
                errors.pop(service, None)
                STREAM_STATE["errors_by_service"] = errors
            # 新终句是真实成功证据：清掉全局旧错误，避免成功后备注还挂着失败。
            STREAM_STATE.update({"last_error": "", "last_error_at": 0.0,
                                 "last_error_kind": "",
                                 "last_error_service": "",
                                 "last_error_hint": "", "reason": ""})
        self.on_final(text, now)

    def _handle_partial(self, handle) -> None:
        with self.lock:
            if self._current is not handle or not self._epoch_ok():
                return
        with STATE_LOCK:
            STREAM_STATE["partials"] = int(STREAM_STATE.get("partials") or 0) + 1

    def _handle_error(self, handle, error) -> None:
        with self.lock:
            if self._current is not handle:
                if handle.get("opening") and self._epoch_ok():
                    handle["opening_error"] = _brief(error)
                return
            if not self._epoch_ok():
                return
            self._current = None
            self._retired.append(handle)
        try:
            handle["session"].stop()
        except Exception:  # noqa: BLE001, S110 - 错误会话交给 join
            pass
        self._record_error(_brief(error), str(handle.get("service") or ""),
                           "服务端报错/连接断开")
        self._state_update(active=False)
        self.printer(f"[电脑声音] 流式断开：{_brief(error)[:120]}")

    def fail_current(self, error) -> None:
        with self.lock:
            handle = self._current
        if handle is not None:
            self._handle_error(handle, error)

    def _connect(self, name: str, make, note: str) -> bool:
        hint = _configured_service_hint()
        handle = {"session": None, "service": hint, "engine": "",
                  "opening": True, "opening_error": ""}

        def _on_final(text):
            self._handle_final(handle, text)

        def _on_partial(_text):
            self._handle_partial(handle)

        def _on_error(error):
            self._handle_error(handle, error)

        try:
            session = make(on_final=_on_final, on_partial=_on_partial,
                           on_error=_on_error, log=lambda msg: self.printer(str(msg)),
                           tag="电脑声音")
            handle["session"] = session
            handle["service"] = _session_attr(session, "service") or hint
            handle["engine"] = _session_attr(session, "engine")
            if not self._live():
                self._stop_and_join(handle)
                return False
            session.start(timeout=10.0)
            handle["opening"] = False
            if handle.get("opening_error"):
                raise RuntimeError(handle["opening_error"])
            if session.is_closed():
                raise RuntimeError("会话启动后立即关闭")
            if not self._live():
                self._stop_and_join(handle)
                return False
            with self.lock:
                if not self._live():
                    stale = True
                else:
                    stale = False
                    self._current = handle
            if stale:
                self._stop_and_join(handle)
                return False
            self._state_update(active=True, reason="", service=handle["service"],
                               engine=handle["engine"])
            self.printer(f"[电脑声音] {name} 流式识别已连上"
                         f"（{note}，断句交给服务端）")
            return True
        except Exception as error:  # noqa: BLE001 - 工厂/start 失败要能重连
            self._record_error(_brief(error),
                               handle.get("service") or hint, "建会话失败")
            self._stop_and_join(handle)
            self.printer(f"[电脑声音] 流式建连失败：{_brief(error)[:100]}")
            return False

    def _run(self) -> None:
        while self._live():
            with self.lock:
                current = self._current
            if current is None:
                self._cleanup_retired()
                if self._make is None:
                    try:
                        name, make, note = self.factory()
                    except Exception as error:  # noqa: BLE001 - 工厂异常也要可见并可重连
                        self._record_error(_brief(error), _configured_service_hint(),
                                           "工厂失败")
                        self._state_update(ready=False)
                        self._stop.wait(2.0)
                        continue
                    self._name, self._note = name, note
                    self._make = make
                    self._ready = bool(make)
                    if self._live():
                        with STATE_LOCK:
                            STREAM_STATE.update({
                                "ready": bool(make), "name": str(name or ""),
                                "reason": "" if make else str(note or ""),
                            })
                    if not make:
                        self._stop.wait(2.0)
                        self._make = None
                        continue
                # 只有音频主循环确认「有声音」才真正建计费会话。
                if not self._wake.wait(0.1):
                    continue
                self._wake.clear()
                if not self._connect(self._name, self._make, self._note):
                    self._stop.wait(2.0)
            else:
                try:
                    closed = bool(current.get("session") is None
                                  or current["session"].is_closed())
                except Exception:  # noqa: BLE001 - 读不到就交给回调/下一轮
                    closed = False
                if closed:
                    with self.lock:
                        if self._current is current:
                            self._current = None
                            self._retired.append(current)
                    self._state_update(active=False)
                self._stop.wait(0.05)
        self._state_update(active=False)

    def shutdown(self) -> None:
        with self.lock:
            self._stop.set()
            handle = self._current
            thread = self._thread
        if handle is not None and handle.get("session") is not None:
            try:
                handle["session"].stop()
            except Exception:  # noqa: BLE001, S110
                pass
            # 保持 current 指向它，停止时到达的终句仍会被消费。
            _join_session(handle["session"])
        with self.lock:
            if self._current is handle:
                self._current = None
        self._cleanup_retired()
        if thread is not None and thread is not threading.current_thread():
            thread.join(STREAM_JOIN_TIMEOUT)
        if self._epoch_ok():
            with STATE_LOCK:
                STREAM_STATE["active"] = False


def _pick_audio_input(printer=None):
    """返回 (录音对象 | None, kind, 显示名)。

    - 设置了 `desktop.app` → 进程回环（kind="process"）。**进程不在就返回 None**，
      由调用方等待重试——绝不偷偷退回「全部声音」，否则用户会莫名其妙听到音乐。
    - 没设置 → 系统默认扬声器的回环（全部电脑声音）。
    """
    from lib import settings

    app = str(settings.get("desktop.app") or "").strip()
    if app:
        try:
            from lib import ploopback

            # 只认「正在出声」的音频会话 PID：Edge 的音频进程和主进程没有父子关系，
            # 按进程名/进程树抓到的是不出声的那个，会静默收不到音频（2026-11-12 实测）
            pid = ploopback.find_audio_pid(app)
            if not pid:
                return None, "process", app
            return ploopback.ProcessLoopback(pid, app), "process", app
        except Exception as error:  # noqa: BLE001 - 回环建不起来也按「等它出现」处理
            if printer:
                printer(f"[电脑声音] 进程回环暂时不可用（{_brief(error)[:60]}）")
            return None, "process", app

    import soundcard

    target = soundcard.default_speaker()
    loop = soundcard.get_microphone(id=str(target.name), include_loopback=True)
    return loop, "loopback", str(target.name)


EPOCH = {"n": 0}      # 开关每切换一次加一，旧线程看到自己过期就退出（防重复线程）


SAMPLE_RATE = 48000     # 回环采集固定 48k（soundcard / 进程回环都是这个）
STREAM_SILENT_RMS = 0.002  # 低于这个电平算没声音：既不推、也不开流（静音推上去会白计费）
STREAM_IDLE = 3.0      # 流式：没声音这么久就关会话（按时长计费，别空转）
TRANSCRIPT_KEEP = 15.0  # STATE 里保留最近这么多秒的识别文本（给上下文用）

STALL_SECONDS = 1.5   # 单次取块最多等这么久；连续 3 次没数据就判定设备假死
STALL_LIMIT = 3
BLOCK_QUEUE = 50      # 攒 5 秒音频；识别慢的时候靠丢最旧的撑住，不许撑爆


def _brief(error: BaseException) -> str:
    """把异常压成一句话：`queue.Full` 这类 `str()` 是空串，直接打 `%s` 日志里只剩一个冒号。"""
    text = str(error).strip()
    return text or type(error).__name__


def _put_latest(blocks: queue.Queue, chunk) -> str:
    """往队列里放最新一块音频，返回 `"ok"` / `"drop"` / `"lost"`。

    - `"ok"`：正常放进去；
    - `"drop"`：队列满了，扔掉最旧的一块才放进去（这块本身进去了）；
    - `"lost"`：连最新的这块也没放进去（正常不会发生，真发生了必须记下来）。

    为什么不能让它抛：泵线程一抛就整个退出，主循环连续 3×STALL_SECONDS 秒拿不到块就会判定
    「回环没数据」重连设备。2026-11-12 实测就是这么断的——日志里一串「取音频失败：」
    （`queue.Full` 的 `str()` 是空串，所以后面什么都没有）紧跟着「回环 4 秒没数据，重连设备」。
    触发条件是识别偶发慢：豆包单次最长等 20 秒（`asr_upload.DOUBAO_WAIT`），而这里只攒了
    5 秒音频，主循环被识别占住一会儿队列就满。
    丢掉最旧的代价是 VAD 少听几帧、这一句可能被切短，比拆掉整条回环重连便宜得多。

    注意返回值必须区分「丢了」和「没丢」：第一版在丢完之后返回 True，结果丢了音频一句日志
    都没有——静默丢音频比丢音频本身更糟，事后完全没法判断这句没识别出来是谁的锅。
    """
    try:
        blocks.put_nowait(chunk)
        return "ok"
    except queue.Full:
        pass
    try:
        blocks.get_nowait()          # 扔掉最旧的一块，给最新的腾位置
    except queue.Empty:
        pass
    try:
        blocks.put_nowait(chunk)
        return "drop"
    except queue.Full:
        return "lost"


def _co_init() -> None:
    """soundcard 走 COM：非主线程用之前必须 CoInitialize，否则报 0x800401f0。

    2026-11-08 实测：把录音放到独立线程后立刻报 CO_E_NOTINITIALIZED，
    整个监听每 2 秒重连一次、永远收不到音频。这类错误在 pythonw 下没有控制台，
    只会表现为「功能时好时坏」，所以在这里固定做一次。
    """
    try:
        import ctypes
        ctypes.windll.ole32.CoInitialize(None)
    except Exception:  # noqa: BLE001, S110 - 初始化失败就让上层重连处理，这里不能抛
        pass


def _stream_factory() -> tuple:
    """按「电脑声音识别服务」挑流式实现：返回 (名字, 建会话的函数) 或 ("", None)。

    凭据从 AstrBot 插件配置读（`lib.stt_creds`）：中台不再自己存一份密钥。
    支持豆包（sauc）、腾讯（asr/v2）和讯飞 RTASR LLM；讯飞经典听写只能
    整段识别，电脑声音没有整段回退，所以明确停用并说明，不回退旧识别服务。
    """
    try:
        from lib import settings, stt_creds

        # 2026-11-14：电脑声音固定流式，只看 desktop.asr_vendor（豆包 / 腾讯 / 讯飞）
        vendor = str(settings.get("desktop.asr_vendor") or "").strip()
        STREAM_STATE["provider"] = vendor
        if vendor not in ("doubao", "tencent", "xunfei"):
            return "", None, f"{vendor or '未选厂商'} 不支持电脑声音流式识别"

        if vendor == "xunfei":
            app_id, api_key, api_secret = _xunfei_triple()
            if not (app_id and api_key and api_secret):
                return "", None, "讯飞缺密钥（APPID / APIKey / APISecret，在 AstrBot 插件设置里填）"
            service = str(settings.get("desktop.asr_service") or "auto")
            if service not in ("auto", "xf_rtasr_llm"):
                if service == "xf_iat_classic":
                    return "", None, ("讯飞语音听写（经典）只能整段识别，"
                                      "电脑声音没有整段回退，已停止")
                return "", None, f"讯飞服务 {service} 不是持续流式服务，电脑声音已停止"

            def _make_xunfei(**kwargs):
                import asr_xunfei_stream

                session = asr_xunfei_stream.open_stream(
                    "xf_rtasr_llm", app_id, api_key, api_secret, **kwargs)
                # 讯飞这条分支不传 end_window_size / vad_silence_ms /
                # max_speak_ms / engines：那些是豆包、腾讯的参数；也没有可选 engine。
                return _label_session(session, "xf_rtasr_llm")

            return "讯飞", _make_xunfei, "服务端断句"

        if vendor == "doubao":
            key = stt_creds.doubao_key()
            if not key:
                return "", None, "豆包缺 API Key（在 AstrBot 插件设置里填）"

            end_window = int(settings.get("desktop.stt_end_window") or 800)

            def _make(**kwargs):
                import asr_doubao_stream

                session = asr_doubao_stream.StreamRecognizer(
                    key, end_window_size=end_window, **kwargs)
                return _label_session(session, "db_stream")

            return "豆包", _make, f"断句窗口 {end_window}ms"

        if vendor == "tencent":
            app_id, secret_id, secret_key = stt_creds.tencent_triple()
            if not (app_id and secret_id and secret_key):
                return "", None, "腾讯缺密钥（在 AstrBot 插件设置里填）"

            vad_ms = int(settings.get("desktop.stt_vad_silence") or 600)
            max_ms = int(settings.get("desktop.stt_max_speak") or 8000)

            engine_options = {}
            service = str(settings.get("desktop.asr_service") or "auto")
            if service != "auto":
                from asr_upload import ENGINE_BY_SERVICE

                selected_engine = str(ENGINE_BY_SERVICE.get(service) or "")
                if not service.startswith("tx_stream_") or not selected_engine:
                    return "", None, f"所选服务 {service} 不是腾讯流式服务"
                engine_options["engines"] = (selected_engine,)

            def _make(**kwargs):
                import asr_tencent_stream

                session, engine = asr_tencent_stream.open_stream(
                    app_id, secret_id, secret_key, vad_silence_ms=vad_ms,
                    max_speak_ms=max_ms, **engine_options, **kwargs)
                if engine != asr_tencent_stream.ENGINE:
                    print(f"[识别] 腾讯流式引擎：{engine}", flush=True)
                return _label_session(session, _tencent_service(engine, service), engine)

            return "腾讯云", _make, f"静音 {vad_ms}ms 断句 / 最长 {max_ms}ms"

        return "", None, ""
    except Exception as error:  # noqa: BLE001 - 取不到就当不支持流式，并说明原因
        return "", None, f"读不到电脑声音流式配置：{str(error)[:60]}"


def _emit_stream_final(text: str, printer, recent) -> None:
    """流式终句：写进最近文本 + 刷新 STATE（在识别线程里调用，只做赋值，不碰界面）。"""
    text = str(text or "").strip()
    if not text:
        return
    now = time.time()
    recent.append((now, text))
    while recent and now - recent[0][0] > TRANSCRIPT_KEEP:
        recent.popleft()
    STATE["text"] = "，".join(one for _, one in recent)
    STATE["at"] = now
    printer(f"[电脑声音] {text}（流式）")


def _session(printer, epoch) -> str:
    """一段「已经连上回环」的会话：返回时就该重连（设备假死/开关变化）。

    只有一条路：**流式**（豆包 / 腾讯 / 讯飞实时转写大模型，断句交给服务端）。
    固定窗口那套已按用户要求删干净；没有支持流式的提供商就别启动监听
    （在 start() 里就拦住，原因写进 STREAM_STATE.reason）。
    """
    import numpy as np

    _co_init()
    audio_in, mode, name = _pick_audio_input(printer)
    process_mode = mode == "process"
    if audio_in is None:
        # 走进程回环但进程不在了：由 watch() 3 秒后重试；这里直接返回，别建空会话
        return "no-process"

    if epoch is None or epoch == EPOCH["n"]:
        STATE["app"] = str(name or "")   # 上下文块标签用：「电脑在放·msedge」
    printer(f"[电脑声音] {'进程回环已就绪：' if process_mode else '回环已就绪：'}{name}")
    blocks: queue.Queue = queue.Queue(maxsize=BLOCK_QUEUE)
    stalls = 0
    last_audible = 0.0

    with audio_in.recorder(samplerate=SAMPLE_RATE, channels=2, blocksize=4800) as recorder:
        drops = {"n": 0}
        last_drop_notice = {"at": 0.0}
        # 本会话的泵线程开关：退出前必须先停它，否则会去读已经关闭的录音对象
        pump_stop = threading.Event()
        pump_thread = {"ref": None}

        def _pump() -> None:
            """单独线程收音频：record() 在设备不送数据时会一直阻塞，不能让它卡住主循环。"""
            _co_init()
            try:
                while (not STOP.is_set() and not pump_stop.is_set()
                       and (epoch is None or epoch == EPOCH["n"])):
                    chunk = recorder.record(numframes=4800)
                    state = _put_latest(blocks, chunk)
                    if state == "ok":
                        continue
                    drops["n"] += 1
                    now = time.time()
                    if now - last_drop_notice["at"] >= 30.0:
                        last_drop_notice["at"] = now
                        printer(f"[电脑声音] 识别跟不上，本轮已丢 {drops['n']} 块音频"
                                f"（每 30 秒最多报一次）")
            except Exception as error:  # noqa: BLE001 - 泵出错交给主循环重连
                printer(f"[电脑声音] 取音频失败：{_brief(error)}")

        pump_thread["ref"] = threading.Thread(target=_pump, name="desktop-pump",
                                              daemon=True)
        pump_thread["ref"].start()

        def _stop_pump() -> None:
            """先停泵再关设备：不然 record() 会读空指针，日志出现「取音频失败：NULL pointer access」。"""
            pump_stop.set()
            ref = pump_thread["ref"]
            if ref is not None:
                ref.join(timeout=STREAM_JOIN_TIMEOUT)

        recent: deque = deque()    # [(时间, 文本)]，只留最近 TRANSCRIPT_KEEP 秒
        connector = DesktopConnector(
            epoch=epoch, printer=printer,
            on_final=lambda text, _at: _emit_stream_final(text, printer, recent))
        try:
            connector.start()
            while not STOP.is_set():
                if epoch is not None and epoch != EPOCH["n"]:
                    printer("[电脑声音] 旧监听线程退出（开关被重新切换过）")
                    _stop_pump()
                    return "epoch"
                try:
                    block = blocks.get(timeout=STALL_SECONDS)
                except queue.Empty:
                    stalls += 1
                    if process_mode:
                        # 进程回环：没数据 = 这个程序当前没出声，属于正常（暂停视频/静音）
                        # 只要进程还在就一直等；进程没了 record() 会抛，让外层重连/重找
                        continue
                    if stalls >= STALL_LIMIT:
                        printer(f"[电脑声音] 回环 {STALL_SECONDS * STALL_LIMIT:.0f} 秒没数据，重连设备")
                        _stop_pump()
                    return "stall"
                    continue
                stalls = 0

                mono = block.mean(axis=1)
                rms = float(np.sqrt(np.mean(mono * mono)))
                pcm = (mono[::3] * 32767.0).astype(np.int16).tobytes()
                now = time.time()
                if rms >= STREAM_SILENT_RMS:
                    last_audible = now
                    connector.request_connect()
                stream = connector.current_session()
                if stream is not None:
                    try:
                        stream.feed(pcm)
                    except Exception as error:  # noqa: BLE001 - 推流失败交给后台重连
                        connector.fail_current(error)
                    if rms < STREAM_SILENT_RMS and now - last_audible >= STREAM_IDLE:
                        connector.shutdown()
                        printer("[电脑声音] 静音关流（按时长计费，不空转）")
                        # 结束这次会话：音频进程下次播放可能换 PID，必须重新解析
                        _stop_pump()
                        return "idle"
        finally:
            connector.shutdown()
            _stop_pump()
    return "closed"


def watch(printer=print, epoch: int | None = None) -> None:
    """循环读系统回环音频；断了就重连，别让一个假死的设备把线程卡死。"""
    waiting = {"said": False}   # 「等选中的应用启动」只提示一次，别刷屏
    while not STOP.is_set() and (epoch is None or epoch == EPOCH["n"]):
        try:
            reason = _session(printer, epoch)
        except Exception as error:  # noqa: BLE001 - 设备被拔/驱动异常都从这里重连
            printer(f"[电脑声音] 回环异常，2 秒后重连：{error}")
            reason = "error"
        if reason in ("no-process", "idle"):
            # 进程不在（还没启动/已退出）：3 秒一轮重试，只在第一次说一句，别刷屏
            if not waiting["said"]:
                waiting["said"] = True
                try:
                    from lib import settings

                    printer(f"[电脑声音] 等待「{settings.get('desktop.app') or '(未设置)'}」"
                            "启动；它开始出声就自动开流式")
                except Exception:  # noqa: BLE001 - 只是提示文案，读不到就算了
                    printer("[电脑声音] 等待选中的应用启动…")
            time.sleep(1.5)
            continue
        waiting["said"] = False
        if reason == "epoch" or STOP.is_set():
            return
        if epoch is not None and epoch != EPOCH["n"]:
            return
        time.sleep(2.0)


STOP = threading.Event()


def stop() -> None:
    """关掉电脑声音监听：先让旧线程/会话失效，再 join 收尾。"""
    global _THREAD

    STOP.set()
    thread = _THREAD
    _THREAD = None
    # 先让旧线程在仍有效的 epoch 下收尾（消费终句），join 完再作废旧 epoch。
    if thread is not None and thread is not threading.current_thread():
        thread.join(STREAM_JOIN_TIMEOUT)
    EPOCH["n"] += 1
    with STATE_LOCK:
        STREAM_STATE["active"] = False


def _launch_watch(printer, epoch) -> None:
    global _THREAD

    def _run() -> None:
        try:
            watch(printer, epoch)
        except Exception as error:  # noqa: BLE001 - 线程异常要留在日志里
            printer(f"[电脑声音] 启动失败：{_brief(error)}")

    _THREAD = threading.Thread(target=_run, name="desktop-listen", daemon=True)
    _THREAD.start()


def start(printer=print) -> None:
    # 先停旧线程（即使下面发现没有可用厂商，也不能把旧线程留在后台）。
    stop()
    with STATE_LOCK:
        STREAM_STATE.update({
            "ready": False, "active": False, "name": "", "reason": "",
            "finals": 0, "partials": 0, "service": "", "engine": "",
            "last_final_at": 0.0, "finals_by_service": {},
            "errors_by_service": {}, "last_error": "",
            "last_error_at": 0.0, "last_error_kind": "",
            "last_error_service": "", "last_error_hint": "",
        })
    try:
        stream_name, make_stream, note = _stream_factory()
    except Exception as error:  # noqa: BLE001 - 工厂异常要可见且允许下次重连
        raw = _brief(error)[:200]
        service = _configured_service_hint()
        kind = _error_kind(raw, STREAM_STATE.get("provider") or "")
        with STATE_LOCK:
            STREAM_STATE.update({
                "ready": False, "active": False, "reason": f"工厂失败：{raw[:80]}",
                "last_error": raw, "last_error_at": time.time(),
                "last_error_kind": kind, "last_error_service": service,
                "last_error_hint": _explain_error(
                    raw, STREAM_STATE.get("provider") or ""),
            })
            if service:
                STREAM_STATE["service"] = service
                errors = dict(STREAM_STATE.get("errors_by_service") or {})
                errors[service] = {"last_error_at": time.time(),
                                   "last_error": raw, "error_kind": kind}
                STREAM_STATE["errors_by_service"] = errors
            else:
                STREAM_STATE["service"] = ""
                STREAM_STATE["engine"] = ""
        printer(f"[电脑声音] 没启动：识别工厂失败（{raw[:80]}）")
        # 工厂异常不把链路钉死：启动监听线程，后台连接器会继续重试。
        STOP.clear()
        EPOCH["n"] += 1
        _launch_watch(printer, EPOCH["n"])
        return
    _note_factory(stream_name, make_stream, note)
    if not stream_name:
        with STATE_LOCK:
            STREAM_STATE.update({
                "active": False, "finals": 0, "partials": 0,
                "service": "", "engine": "", "last_final_at": 0.0,
                "finals_by_service": {}, "errors_by_service": {},
                "last_error": "", "last_error_at": 0.0,
                "last_error_kind": "", "last_error_service": "",
                "last_error_hint": "",
            })
        detail = f"（{note}）" if note else ""
        printer("[电脑声音] 没启动：这条链路固定走流式，请把「电脑声音识别服务」选成"
                "豆包、腾讯云或讯飞（只支持实时转写大模型），并在 AstrBot 插件设置里"
                f"填好对应密钥{detail}")
        return
    with STATE_LOCK:
        STREAM_STATE.update({"active": False, "finals": 0, "partials": 0,
                             "last_error": "", "last_error_at": 0.0,
                             "last_error_kind": "", "last_error_service": "",
                             "last_error_hint": "", "last_final_at": 0.0,
                             "service": "", "engine": "",
                             "finals_by_service": {}, "errors_by_service": {}})
    STOP.clear()
    EPOCH["n"] += 1
    _launch_watch(printer, EPOCH["n"])
