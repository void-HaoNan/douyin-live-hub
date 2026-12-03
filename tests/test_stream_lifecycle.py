"""流式会话生命周期（离线）：工厂不启动、start 防重入、任何退出都置 closed。

守 M5 Task12 的契约：
1. `open_stream` 只返回**未启动**会话，start 的所有权只在调用方手里；
   工厂里再 start 一次、调用方又 start 一次，会建出两个音频队列消费者。
2. 重复调用 `start()` 不能多出第二个消费者；start 不能在会话已关闭时假装成功。
3. 远端关流、WSMsgType.ERROR、服务端错误帧、握手异常、主动 `stop()` 之后
   `is_closed()` 必须为真；stop 幂等且只唤醒一次，on_error 最多一次。
4. stop 之后发送侧卡在背压里要被取消；EOS、终句等待和连接关闭都有超时，
   线程不会无限泄漏；正常 stop 仍要发 EOS 并等终句。
5. join() 默认值覆盖 EOS + 4 秒终句等待，调用方不用自己猜收尾时间。
6. 豆包握手首帧必须是二进制；TEXT/CLOSE 不能当成握手成功。

不联网：把 aiohttp.ClientSession 换成内存假连接（FakeClientSession/FakeWs），
远端消息由测试线程用 `loop.call_soon_threadsafe` 推进（asyncio.Queue 不能跨线程直接写）。
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import queue
import sys
import threading
import time
import types
from typing import ClassVar

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import aiohttp

import asr_doubao_stream
import asr_stream
import asr_tencent_stream

_CLOSE = object()


# ---------- 假 WebSocket / 假 aiohttp ----------
class FakeWs:
    """一个内存 WebSocket：`sent` 记发出去的帧，inbox 里的消息给接收循环。"""

    def __init__(self, initial=()) -> None:
        self.loop = asyncio.get_running_loop()
        self._inbox: asyncio.Queue = asyncio.Queue()
        for item in initial:
            self._inbox.put_nowait(item)
        self.sent: list[bytes] = []
        self.closed = False
        #: 模拟远端已关流后继续发送：send_bytes 直接抛错
        self.fail_sends = False
        self.send_attempts = 0

    async def send_bytes(self, data: bytes) -> None:
        self.send_attempts += 1
        if self.fail_sends:
            raise ConnectionResetError("模拟连接已被远端关闭")
        self.sent.append(bytes(data))

    async def receive(self, timeout: float | None = None):
        if timeout is None:
            return await self._inbox.get()
        return await asyncio.wait_for(self._inbox.get(), timeout)

    def push(self, message) -> None:
        """从测试线程推一条消息给接收循环。"""
        try:
            self.loop.call_soon_threadsafe(self._inbox.put_nowait, message)
        except RuntimeError:  # 事件循环已关：会话早就结束了，推不进去也无所谓
            pass

    def remote_close(self) -> None:
        """模拟远端关流：迭代结束，接收任务正常返回。"""
        try:
            self.loop.call_soon_threadsafe(self._inbox.put_nowait, _CLOSE)
        except RuntimeError:  # 事件循环已关
            pass

    def __aiter__(self):
        return self

    async def __anext__(self):
        item = await self._inbox.get()
        if item is _CLOSE:
            raise StopAsyncIteration
        return item

    async def close(self) -> None:
        self.closed = True


class _WsContext:
    def __init__(self, ws: FakeWs) -> None:
        self.ws = ws

    async def __aenter__(self):
        return self.ws

    async def __aexit__(self, *exc):
        return False


class FakeClientSession:
    """替掉 aiohttp.ClientSession；每个会话记一条 FakeWs 供测试推动消息。"""

    initial: ClassVar[tuple] = ()
    instances: ClassVar[list] = []

    def __init__(self, *args, **kwargs) -> None:
        self.ws = FakeWs(type(self).initial)
        self.timeout = None
        type(self).instances.append(self)

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    def ws_connect(self, url, *, headers=None, max_msg_size=0, timeout=None):
        # 和运行目录 aiohttp 3.14.5 的真实签名一致：没有 close_timeout
        self.timeout = timeout
        return _WsContext(self.ws)


class FakeAiohttp:
    ClientSession = FakeClientSession
    ClientTimeout = aiohttp.ClientTimeout
    ClientWSTimeout = aiohttp.ClientWSTimeout
    WSMsgType = aiohttp.WSMsgType


def patch_aiohttp(*modules):
    saved = []
    for module in modules:
        saved.append((module, module.aiohttp))
        module.aiohttp = FakeAiohttp
    return saved


def restore_aiohttp(saved) -> None:
    for module, original in saved:
        module.aiohttp = original


def reset_fakes(initial=()) -> None:
    FakeClientSession.initial = tuple(initial)
    FakeClientSession.instances.clear()


# ---------- 计数队列：量「同一时刻有几个消费者在 get」 ----------
class CountingQueue(queue.Queue):
    def __init__(self) -> None:
        super().__init__()
        self._counter = threading.Lock()
        self.active = 0
        self.peak = 0
        self.puts = 0

    def put(self, item, *args, **kwargs):
        with self._counter:
            self.puts += 1
        return super().put(item, *args, **kwargs)

    def get(self, *args, **kwargs):
        with self._counter:
            self.active += 1
            self.peak = max(self.peak, self.active)
        try:
            return super().get(*args, **kwargs)
        finally:
            with self._counter:
                self.active -= 1


def wait_for(predicate, timeout: float = 3.0, interval: float = 0.02) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return bool(predicate())


def patch_constant(name: str, value, fallback):
    original = getattr(asr_stream, name, fallback)
    setattr(asr_stream, name, value)
    return original


def restore_constant(name: str, original) -> None:
    setattr(asr_stream, name, original)


def shutdown(session) -> None:
    """测试收尾：停会话并多塞几个 None，把旧实现里多出来的消费者也叫醒。"""
    try:
        session.stop()
    except Exception:  # noqa: BLE001, S110 - 收尾失败不影响判定
        pass
    for _ in range(4):
        try:
            session._queue.put(None)
        except Exception:  # noqa: BLE001
            break
    try:
        session.join(2.0)
    except Exception:  # noqa: BLE001, S110 - 收尾失败不影响判定
        pass


# ---------- 公共会话的探针 ----------
class ProbeStream(asr_stream.StreamSession):
    name = "测试流式"

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.handshakes = 0
        self.eos = 0
        self.fail_handshake = ""

    async def _open(self):
        return "wss://fake.invalid/asr", {}

    async def _handshake(self, ws):
        self.handshakes += 1
        if self.fail_handshake:
            raise RuntimeError(self.fail_handshake)

    async def _send_eos(self, ws):
        self.eos += 1

    async def _handle(self, message):
        return False


def new_probe(**kwargs):
    kwargs.setdefault("log", lambda _m: None)
    session = ProbeStream(tag="测试", **kwargs)
    session._queue = CountingQueue()
    return session


class BlockedSendStream(ProbeStream):
    """发送侧卡在背压里：`_send_audio` 永远不返回。"""

    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.send_started = threading.Event()

    async def _send_audio(self, ws, chunk):
        self.send_started.set()
        await asyncio.Event().wait()


class StalledEosStream(ProbeStream):
    """收尾帧也发不出去：EOS 永远阻塞。"""

    async def _send_eos(self, ws):
        self.eos += 1
        await asyncio.Event().wait()


class StopInHandshakeStream(ProbeStream):
    """握手期间被关闭：start() 不能返回成功。"""

    async def _handshake(self, ws):
        self._shutdown()


class BlockedHandshakeStream(ProbeStream):
    """握手永远不返回：stop() 要能把它取消，start() 不能干等超时。"""

    async def _handshake(self, ws):
        await asyncio.Event().wait()


class DrainErrorStream(ProbeStream):
    """收尾等待终句时接收侧异常：要记录日志，但不能误报 on_error。"""

    async def _receive(self, ws):
        await asyncio.sleep(0.05)
        raise RuntimeError("drain 断裂")


class SendingEosStream(ProbeStream):
    """收尾真的往 ws 发一帧，用来验证 EOS 发送失败的处理。"""

    async def _send_eos(self, ws):
        self.eos += 1
        await ws.send_bytes(b"eos")


# ---------- 测试 ----------
def test_repeated_start_creates_single_consumer(failures: list) -> None:
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = new_probe()
    try:
        session.start(timeout=5.0)
        session.start(timeout=5.0)   # 调用方重复 start（历史上 mic/desktop 确实这么做）
        if not wait_for(lambda: session._queue.active >= 1, 2.0):
            failures.append("会话 start 之后没有消费者在等音频队列")
        time.sleep(0.3)              # 给旧实现的第二个线程留出连接/入队时间
        peak = session._queue.peak
        if peak != 1:
            failures.append(f"重复 start 建了 {peak} 个音频队列消费者（应为 1）")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_remote_close_marks_closed(failures: list) -> None:
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = new_probe()
    try:
        session.start(timeout=5.0)
        FakeClientSession.instances[-1].ws.remote_close()
        if not wait_for(session.is_closed, 3.0):
            failures.append("远端关流后 is_closed() 仍为假")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("远端关流后会话线程没有退出（队列没人叫醒）")
        before = session._queue.puts
        session.feed(b"\x00\x00")
        if session._queue.puts != before:
            failures.append("会话已关闭，feed() 还在往队列里塞音频")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_start_failure_closes_session(failures: list) -> None:
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = new_probe()
    session.fail_handshake = "握手被拒"
    try:
        try:
            session.start(timeout=5.0)
            failures.append("握手失败时 start() 没有抛异常")
        except RuntimeError as error:
            if "握手被拒" not in str(error):
                failures.append(f"start() 抛的异常丢了原因：{error}")
        if not session.is_closed():
            failures.append("start() 失败后会话没有标记关闭（调用方会继续喂音频）")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("start() 失败后会话线程仍在")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_stop_is_idempotent_and_wakes_sender(failures: list) -> None:
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = new_probe()
    try:
        session.start(timeout=5.0)
        session.stop()
        session.stop()
        if not session.is_closed():
            failures.append("stop() 之后 is_closed() 仍为假")
        if not wait_for(lambda: session.eos == 1, 2.0):
            failures.append("stop() 没有叫醒发送循环（EOS 没发出去）")
        before = session._queue.puts
        session.feed(b"\x01\x02")
        if session._queue.puts != before:
            failures.append("stop() 之后 feed() 还在塞音频")
        FakeClientSession.instances[-1].ws.remote_close()
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("stop() 之后发送线程还阻塞在队列上")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_stop_cancels_backpressured_send(failures: list) -> None:
    """stop 时发送侧卡在背压里：要取消发送、发 EOS、线程在关闭超时内退出。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = BlockedSendStream(log=lambda _m: None, tag="测试")
    session._queue = CountingQueue()
    old_eos = patch_constant("EOS_TIMEOUT", 0.2, 2.0)
    old_drain = patch_constant("DRAIN_TIMEOUT", 0.2, 4.0)
    try:
        session.start(timeout=5.0)
        session.feed(b"\x00\x00" * 800)
        if not session.send_started.wait(2.0):
            failures.append("测试没把发送侧卡住（_send_audio 没被调用）")
        session.stop()
        if not wait_for(lambda: session.eos == 1, 2.0):
            failures.append("背压卡死时 stop() 没有取消发送并发出 EOS")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("背压卡死时 stop() 后线程仍然活着（没有关闭超时）")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_constant("EOS_TIMEOUT", old_eos)
        restore_constant("DRAIN_TIMEOUT", old_drain)
        restore_aiohttp(saved)


def test_stop_eos_timeout_bounds_thread(failures: list) -> None:
    """EOS 本身卡死也要有超时，不能把会话线程永远留在发送里。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    logs: list[str] = []
    errors: list = []
    session = StalledEosStream(log=logs.append, on_error=errors.append, tag="测试")
    session._queue = CountingQueue()
    old_eos = patch_constant("EOS_TIMEOUT", 0.2, 2.0)
    old_drain = patch_constant("DRAIN_TIMEOUT", 0.2, 4.0)
    try:
        session.start(timeout=5.0)
        session.stop()
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("EOS 卡死时 stop() 后线程仍然活着（EOS 没有超时）")
        if not any("收尾帧" in line for line in logs):
            failures.append(f"EOS 超时没有记录日志：{logs}")
        if errors:
            failures.append(f"正常 stop 的 EOS 超时被误报 on_error：{errors}")
        if not session.is_closed():
            failures.append("EOS 卡死时会话没有标记关闭")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_constant("EOS_TIMEOUT", old_eos)
        restore_constant("DRAIN_TIMEOUT", old_drain)
        restore_aiohttp(saved)


def test_stop_puts_single_wakeup(failures: list) -> None:
    """stop 幂等：重复调用不能每次都往队列塞 None。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = new_probe()
    try:
        session.start(timeout=5.0)
        before = session._queue.puts
        for _ in range(5):
            session.stop()
        puts = session._queue.puts - before
        if puts != 1:
            failures.append(f"重复 stop 往队列塞了 {puts} 次 None（应为 1）")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_aiohttp(saved)


def test_stop_after_remote_close_does_not_report_error(failures: list) -> None:
    """正常 stop 撞上远端已关流：EOS 失败只能记日志，不能误报 on_error。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    logs: list[str] = []
    errors: list = []
    session = SendingEosStream(log=logs.append, on_error=errors.append, tag="测试")
    session._queue = CountingQueue()
    try:
        session.start(timeout=5.0)
        ws = FakeClientSession.instances[-1].ws
        ws.fail_sends = True
        session.stop()
        if not wait_for(lambda: ws.send_attempts > 0, 2.0):
            failures.append("stop() 没有尝试发送 EOS")
        ws.remote_close()
        session.join(3.0)
        if errors:
            failures.append(f"正常 stop 与远端关流竞态被误报 on_error：{errors}")
        if not any("收尾帧" in line for line in logs):
            failures.append(f"EOS 失败被静默吞了（没有收尾日志）：{logs}")
        if session._thread is not None and session._thread.is_alive():
            failures.append("stop 竞态结束后线程仍在")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_drain_error_is_logged_not_reported(failures: list) -> None:
    """收尾等终句时接收侧异常：记录日志，但不当作会话错误上报。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    logs: list[str] = []
    errors: list = []
    session = DrainErrorStream(log=logs.append, on_error=errors.append, tag="测试")
    session._queue = CountingQueue()
    try:
        session.start(timeout=5.0)
        session.stop()
        session.join(3.0)
        if not any("drain 断裂" in line for line in logs):
            failures.append(f"drain 异常被静默吞了：{logs}")
        if errors:
            failures.append(f"正常 stop 的 drain 异常被误报 on_error：{errors}")
        if session._thread is not None and session._thread.is_alive():
            failures.append("drain 异常后线程仍在")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_aiohttp(saved)


def test_error_callback_at_most_once(failures: list) -> None:
    errors: list = []
    session = new_probe(on_error=errors.append)
    session._notify_error("第一次")
    session._notify_error("第二次")
    if len(errors) != 1:
        failures.append(f"on_error 被调用了 {len(errors)} 次（最多 1 次）")


def test_ws_error_message_is_reported(failures: list) -> None:
    """WSMsgType.ERROR 不能悄悄结束：要有日志和 on_error，且会话关闭。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    logs: list[str] = []
    errors: list = []
    session = new_probe(log=logs.append, on_error=errors.append)
    try:
        session.start(timeout=5.0)
        FakeClientSession.instances[-1].ws.push(
            types.SimpleNamespace(type=aiohttp.WSMsgType.ERROR,
                                  data=RuntimeError("底层断开")))
        if not wait_for(lambda: len(errors) == 1, 2.0):
            failures.append(f"WSMsgType.ERROR 没有上报 on_error：{errors}")
        if not any("WebSocket" in line or "底层断开" in line for line in logs):
            failures.append(f"WSMsgType.ERROR 没有日志：{logs}")
        if not wait_for(session.is_closed, 2.0):
            failures.append("WSMsgType.ERROR 后会话没有关闭")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("WSMsgType.ERROR 后线程仍在")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_ws_connect_uses_real_client_ws_timeout(failures: list) -> None:
    """生产必须用运行目录真实的 ws_connect(timeout=ClientWSTimeout)，不能传 close_timeout。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = new_probe()
    try:
        try:
            session.start(timeout=5.0)
        except Exception as error:  # noqa: BLE001 - 旧实现会在这里 TypeError
            failures.append(f"按真实 ws_connect 签名建连失败：{type(error).__name__}: {error}")
            return
        timeout = FakeClientSession.instances[-1].timeout
        if not isinstance(timeout, aiohttp.ClientWSTimeout):
            failures.append(f"ws_connect 的 timeout 不是 ClientWSTimeout：{timeout!r}")
        elif timeout.ws_close != asr_stream.CLOSE_TIMEOUT:
            failures.append(f"ws_close 应为 {asr_stream.CLOSE_TIMEOUT}，实际 {timeout.ws_close}")
        try:
            inspect.signature(aiohttp.ClientSession.ws_connect).bind(
                None, "wss://fake.invalid/asr", timeout=timeout)
        except TypeError as error:
            failures.append(f"真实 ws_connect 签名不接受 timeout=ClientWSTimeout：{error}")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_aiohttp(saved)


def test_start_does_not_succeed_after_close(failures: list) -> None:
    """握手期间会话已关闭（stop/远端），start() 不能当成功返回。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = StopInHandshakeStream(log=lambda _m: None, tag="测试")
    session._queue = CountingQueue()
    try:
        try:
            session.start(timeout=5.0)
            failures.append("握手期间已关闭，start() 仍返回成功")
        except RuntimeError:
            pass
        if not session.is_closed():
            failures.append("握手期间关闭后 is_closed() 仍为假")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("start() 拒绝后线程仍在")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_aiohttp(saved)


def test_stop_wakes_blocked_start(failures: list) -> None:
    """握手卡住时 stop() 必须取消握手并叫醒 start()，不能干等 8 秒超时。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream)
    session = BlockedHandshakeStream(log=lambda _m: None, tag="测试")
    session._queue = CountingQueue()
    outcome: dict = {}

    def _start() -> None:
        started = time.time()
        try:
            session.start(timeout=8.0)
            outcome["ok"] = True
        except RuntimeError as error:
            outcome["error"] = str(error)
            outcome["elapsed"] = time.time() - started

    worker = threading.Thread(target=_start, daemon=True)
    try:
        worker.start()
        time.sleep(0.2)
        session.stop()
        worker.join(2.0)
        if outcome.get("ok"):
            failures.append("握手卡住时 stop() 后 start() 仍返回成功")
        if "elapsed" not in outcome or outcome["elapsed"] > 1.5:
            failures.append(f"stop() 没有及时叫醒阻塞的 start()：{outcome}")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("握手卡住时 stop() 后线程仍然活着")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_aiohttp(saved)


def test_join_default_covers_eos_and_drain(failures: list) -> None:
    """join 默认值要覆盖 EOS + 4 秒终句等待，调用方不用自己猜。"""
    default = inspect.signature(asr_stream.StreamSession.join).parameters["timeout"].default
    need = (getattr(asr_stream, "EOS_TIMEOUT", 2.0)
            + getattr(asr_stream, "DRAIN_TIMEOUT", 4.0))
    if default < need:
        failures.append(f"join 默认 {default}s 短于 EOS+终句等待 {need}s")


def test_normal_stop_waits_for_late_final(failures: list) -> None:
    """正常 stop 仍要等终句：3.4 秒后才到的终句，join() 默认值必须等到。"""
    reset_fakes()
    saved = patch_aiohttp(asr_stream, asr_tencent_stream)
    finals: list[str] = []
    errors: list = []
    session = asr_tencent_stream.TencentStream(
        "1250000000", "AKIDtest", "KEYtest", on_final=finals.append,
        on_error=errors.append, log=lambda _m: None, tag="测试")
    session._queue = CountingQueue()
    try:
        session.start(timeout=5.0)
        session.feed(b"\x00\x00" * 1600)
        session.stop()
        ws = FakeClientSession.instances[-1].ws

        def _late_final() -> None:
            time.sleep(3.4)
            payload = json.dumps({"code": 0, "final": 1, "result": {
                "slice_type": 2, "voice_text_str": "迟到的终句。"}}, ensure_ascii=False)
            ws.push(_text(payload))

        pusher = threading.Thread(target=_late_final, daemon=True)
        pusher.start()
        session.join()
        pusher.join(1.0)
        if finals != ["迟到的终句。"]:
            failures.append(f"stop 后 3.4 秒的终句没等到：{finals}")
        if errors:
            failures.append(f"正常 stop 等待终句时误报 on_error：{errors}")
        if session._thread is not None and session._thread.is_alive():
            failures.append("终句到达后会话线程仍未退出")
    finally:
        if FakeClientSession.instances:
            FakeClientSession.instances[-1].ws.remote_close()
        shutdown(session)
        restore_aiohttp(saved)


def test_start_validation_failure_closes(failures: list) -> None:
    """缺密钥/凭据时 start() 在连网前就失败，会话也必须标记关闭（调用方别继续喂）。"""
    doubao = asr_doubao_stream.StreamRecognizer("", log=lambda _m: None, tag="测试")
    try:
        doubao.start()
        failures.append("豆包缺 API Key 时 start() 没有抛错")
    except RuntimeError:
        pass
    if not doubao.is_closed():
        failures.append("豆包缺 API Key 时 start() 失败没有关闭会话")

    tencent = asr_tencent_stream.TencentStream("", "", "", log=lambda _m: None, tag="测试")
    try:
        tencent.start()
        failures.append("腾讯缺凭据时 start() 没有抛错")
    except RuntimeError:
        pass
    if not tencent.is_closed():
        failures.append("腾讯缺凭据时 start() 失败没有关闭会话")


def _doubao_hello() -> bytes:
    body = json.dumps({"result": {}}).encode()
    return asr_doubao_stream.frame(
        asr_doubao_stream.MSG_FULL_SERVER_RESPONSE, asr_doubao_stream.FLAG_NO_SEQUENCE,
        asr_doubao_stream.SERIALIZATION_JSON, asr_doubao_stream.COMPRESSION_NONE, body)


def _doubao_utterance(text: str, definite: bool) -> bytes:
    body = json.dumps({"result": {"utterances": [
        {"text": text, "definite": definite}]}}).encode()
    return asr_doubao_stream.frame(
        asr_doubao_stream.MSG_FULL_SERVER_RESPONSE, asr_doubao_stream.FLAG_NO_SEQUENCE,
        asr_doubao_stream.SERIALIZATION_JSON, asr_doubao_stream.COMPRESSION_NONE, body)


def _binary(data: bytes):
    return types.SimpleNamespace(type=aiohttp.WSMsgType.BINARY, data=data)


def _text(data: str):
    return types.SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=data)


def _new_doubao(*, on_final=None, on_error=None):
    session = asr_doubao_stream.StreamRecognizer(
        "fake-key", on_final=on_final, on_error=on_error,
        log=lambda _m: None, tag="测试")
    session._queue = CountingQueue()
    return session


def test_doubao_repeated_start_creates_single_consumer(failures: list) -> None:
    reset_fakes([_binary(_doubao_hello())])
    saved = patch_aiohttp(asr_stream, asr_doubao_stream)
    session = _new_doubao()
    try:
        session.start(timeout=5.0)
        session.start(timeout=5.0)
        if not wait_for(lambda: session._queue.active >= 1, 2.0):
            failures.append("豆包会话 start 之后没有消费者在等音频队列")
        time.sleep(0.3)
        peak = session._queue.peak
        if peak != 1:
            failures.append(f"豆包重复 start 建了 {peak} 个音频队列消费者（应为 1）")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_doubao_remote_close_marks_closed(failures: list) -> None:
    reset_fakes([_binary(_doubao_hello())])
    saved = patch_aiohttp(asr_stream, asr_doubao_stream)
    finals: list[str] = []
    session = _new_doubao(on_final=finals.append)
    try:
        session.start(timeout=5.0)
        ws = FakeClientSession.instances[-1].ws
        ws.push(_binary(_doubao_utterance("你好。", True)))
        if not wait_for(lambda: finals == ["你好。"], 2.0):
            failures.append(f"豆包终句没回调：{finals}")
        ws.remote_close()
        if not wait_for(session.is_closed, 3.0):
            failures.append("豆包远端关流后 is_closed() 仍为假")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("豆包远端关流后线程没有退出（队列没人叫醒）")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_doubao_error_frame_marks_closed(failures: list) -> None:
    reset_fakes([_binary(_doubao_hello())])
    saved = patch_aiohttp(asr_stream, asr_doubao_stream)
    errors: list = []
    session = _new_doubao(on_error=errors.append)
    try:
        session.start(timeout=5.0)
        body = json.dumps({"error": "测试错误"}).encode()
        raw = asr_doubao_stream.frame(
            asr_doubao_stream.MSG_ERROR, asr_doubao_stream.FLAG_NO_SEQUENCE,
            asr_doubao_stream.SERIALIZATION_JSON, asr_doubao_stream.COMPRESSION_NONE, body)
        FakeClientSession.instances[-1].ws.push(_binary(raw))
        if not wait_for(lambda: len(errors) == 1, 2.0):
            failures.append(f"豆包错误帧没有回调 on_error：{errors}")
        if not wait_for(session.is_closed, 3.0):
            failures.append("豆包错误帧之后 is_closed() 仍为假")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_doubao_text_hello_rejected(failures: list) -> None:
    """豆包首帧是 TEXT（例如错误 JSON）时不能当成握手成功。"""
    reset_fakes([_text('{"error": "拒绝"}')])
    saved = patch_aiohttp(asr_stream, asr_doubao_stream)
    session = _new_doubao()
    try:
        try:
            session.start(timeout=3.0)
            failures.append("豆包 TEXT 首帧被当成握手成功")
        except RuntimeError as error:
            if "TEXT" not in str(error) and "二进制" not in str(error):
                failures.append(f"豆包 TEXT 首帧的报错没说清帧类型：{error}")
        if not session.is_closed():
            failures.append("豆包 TEXT 首帧拒绝后会话没有关闭")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("豆包 TEXT 首帧拒绝后线程仍在")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def test_doubao_close_hello_rejected(failures: list) -> None:
    """豆包首帧是 CLOSE（服务端先关）时不能当成握手成功。"""
    reset_fakes([types.SimpleNamespace(type=aiohttp.WSMsgType.CLOSE, data=1000)])
    saved = patch_aiohttp(asr_stream, asr_doubao_stream)
    session = _new_doubao()
    try:
        try:
            session.start(timeout=3.0)
            failures.append("豆包 CLOSE 首帧被当成握手成功")
        except RuntimeError as error:
            if "CLOSE" not in str(error) and "二进制" not in str(error):
                failures.append(f"豆包 CLOSE 首帧的报错没说清帧类型：{error}")
        if not session.is_closed():
            failures.append("豆包 CLOSE 首帧拒绝后会话没有关闭")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("豆包 CLOSE 首帧拒绝后线程仍在")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


class CountingTencent(asr_tencent_stream.TencentStream):
    starts = 0

    def __init__(self, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self._queue = CountingQueue()

    def start(self, timeout: float = 10.0) -> None:
        type(self).starts += 1
        super().start(timeout)


def _open_with_fake_engines(failures: list):
    """用假 engine_ok + 计数子类调 open_stream；返回 (session, engine)。"""
    reset_fakes()
    saved_http = patch_aiohttp(asr_stream, asr_tencent_stream)
    real_ok, real_cls = asr_tencent_stream.engine_ok, asr_tencent_stream.TencentStream
    CountingTencent.starts = 0
    asr_tencent_stream.engine_ok = lambda *_a, **_k: True
    asr_tencent_stream.TencentStream = CountingTencent
    try:
        session, engine = asr_tencent_stream.open_stream("1250000000", "AKIDtest", "KEYtest")
    except Exception as error:  # noqa: BLE001 - 工厂抛错也要还原模块
        failures.append(f"open_stream 抛异常：{error}")
        restore_aiohttp(saved_http)
        asr_tencent_stream.engine_ok, asr_tencent_stream.TencentStream = real_ok, real_cls
        return None, ""
    # 先别还原：返回的会话可能已被旧实现启动，收尾还要靠假连接
    return session, engine, (saved_http, real_ok, real_cls)


def test_tencent_factory_returns_unstarted(failures: list) -> None:
    result = _open_with_fake_engines(failures)
    if not result or result[0] is None:
        return
    session, engine, saved = result
    saved_http, real_ok, real_cls = saved
    try:
        if CountingTencent.starts != 0:
            failures.append(f"open_stream 自己调了 {CountingTencent.starts} 次 start（应为 0，start 归调用方）")
        if engine != asr_tencent_stream.ENGINE:
            failures.append(f"工厂返回的引擎不对：{engine}")
        if session._thread is not None:
            failures.append("open_stream 返回的会话已经起了线程（应为未启动）")
        if session.is_closed():
            failures.append("open_stream 返回的会话不该是已关闭状态")
        if session._vad_silence_ms != asr_tencent_stream.VAD_SILENCE_MS:
            failures.append("腾讯静音断句参数没保留")
        if session._max_speak_ms != asr_tencent_stream.MAX_SPEAK_MS:
            failures.append("腾讯最长一句参数没保留")
    finally:
        shutdown(session)
        restore_aiohttp(saved_http)
        asr_tencent_stream.engine_ok, asr_tencent_stream.TencentStream = real_ok, real_cls


def test_tencent_factory_then_caller_start_single_consumer(failures: list) -> None:
    result = _open_with_fake_engines(failures)
    if not result or result[0] is None:
        return
    session, _engine, saved = result
    saved_http, real_ok, real_cls = saved
    try:
        session.start(timeout=5.0)   # 调用方（mic_listen/desktop_listen）唯一的一次 start
        if CountingTencent.starts != 1:
            failures.append(f"工厂 + 调用方共 start 了 {CountingTencent.starts} 次（应为 1）")
        if not wait_for(lambda: session._queue.active >= 1, 2.0):
            failures.append("腾讯会话没有消费者在等音频队列")
        time.sleep(0.3)
        peak = session._queue.peak
        if peak != 1:
            failures.append(f"工厂 + 调用方 start 建了 {peak} 个音频队列消费者（应为 1）")
        if session.is_closed():
            failures.append("腾讯会话刚启动就被标成已关闭")
    finally:
        shutdown(session)
        restore_aiohttp(saved_http)
        asr_tencent_stream.engine_ok, asr_tencent_stream.TencentStream = real_ok, real_cls


def test_tencent_engine_fallback_does_not_start(failures: list) -> None:
    reset_fakes()
    saved_http = patch_aiohttp(asr_stream, asr_tencent_stream)
    real_ok, real_cls = asr_tencent_stream.engine_ok, asr_tencent_stream.TencentStream
    calls: list[str] = []

    def fake_ok(_app, _sid, _key, engine):
        calls.append(engine)
        return engine == asr_tencent_stream.TENCENT_ENGINES[1]

    CountingTencent.starts = 0
    asr_tencent_stream.engine_ok = fake_ok
    asr_tencent_stream.TencentStream = CountingTencent
    session = None
    try:
        session, engine = asr_tencent_stream.open_stream("1250000000", "AKIDtest", "KEYtest")
        if engine != asr_tencent_stream.TENCENT_ENGINES[1]:
            failures.append(f"第一个引擎不可用后没换下一个：{engine}")
        if calls != list(asr_tencent_stream.TENCENT_ENGINES[:2]):
            failures.append(f"引擎探测顺序不对：{calls}")
        if CountingTencent.starts != 0:
            failures.append(f"换引擎时工厂自己 start 了 {CountingTencent.starts} 次")
    finally:
        if session is not None:
            shutdown(session)
        restore_aiohttp(saved_http)
        asr_tencent_stream.engine_ok, asr_tencent_stream.TencentStream = real_ok, real_cls


def test_tencent_final_frame_marks_closed(failures: list) -> None:
    reset_fakes()
    saved = patch_aiohttp(asr_stream, asr_tencent_stream)
    finals: list[str] = []
    session = asr_tencent_stream.TencentStream(
        "1250000000", "AKIDtest", "KEYtest", on_final=finals.append,
        log=lambda _m: None, tag="测试")
    session._queue = CountingQueue()
    try:
        session.start(timeout=5.0)
        session.feed(b"\x00\x00" * 1600)
        payload = json.dumps({"code": 0, "final": 1, "result": {
            "slice_type": 2, "voice_text_str": "今天天气不错。"}}, ensure_ascii=False)
        FakeClientSession.instances[-1].ws.push(_text(payload))
        if not wait_for(lambda: finals == ["今天天气不错。"], 2.0):
            failures.append(f"腾讯终句没回调：{finals}")
        if not wait_for(session.is_closed, 3.0):
            failures.append("腾讯服务端标记 final=1 后 is_closed() 仍为假")
        session.join(2.0)
        if session._thread is not None and session._thread.is_alive():
            failures.append("腾讯 final=1 后线程没有退出")
    finally:
        shutdown(session)
        restore_aiohttp(saved)


def main() -> int:
    failures: list[str] = []
    tests = (
        test_repeated_start_creates_single_consumer,
        test_remote_close_marks_closed,
        test_start_failure_closes_session,
        test_start_validation_failure_closes,
        test_ws_connect_uses_real_client_ws_timeout,
        test_start_does_not_succeed_after_close,
        test_stop_is_idempotent_and_wakes_sender,
        test_stop_cancels_backpressured_send,
        test_stop_eos_timeout_bounds_thread,
        test_stop_puts_single_wakeup,
        test_stop_after_remote_close_does_not_report_error,
        test_drain_error_is_logged_not_reported,
        test_error_callback_at_most_once,
        test_ws_error_message_is_reported,
        test_stop_wakes_blocked_start,
        test_join_default_covers_eos_and_drain,
        test_normal_stop_waits_for_late_final,
        test_doubao_repeated_start_creates_single_consumer,
        test_doubao_remote_close_marks_closed,
        test_doubao_error_frame_marks_closed,
        test_doubao_text_hello_rejected,
        test_doubao_close_hello_rejected,
        test_tencent_factory_returns_unstarted,
        test_tencent_factory_then_caller_start_single_consumer,
        test_tencent_engine_fallback_does_not_start,
        test_tencent_final_frame_marks_closed,
    )
    for test in tests:
        before = len(failures)
        try:
            test(failures)
        except Exception as error:  # noqa: BLE001 - 一条用例崩了不能吞掉其它用例
            failures.append(f"{test.__name__} 崩溃：{type(error).__name__}: {error}")
        if len(failures) == before:
            print(f"  ✓ {test.__name__}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"流式会话生命周期测试：{len(failures)} 项失败")
        return 1
    print(f"流式会话生命周期测试：{len(tests)} 项全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
