"""流式识别的公共外壳：一个线程 + 一个队列 + 一条 WebSocket。

各家协议只实现钩子：_open（连哪、带什么头）、_handshake（首帧）、
_send_audio（一包 PCM 怎么发）、_send_eos（怎么收尾）、_handle（收到什么）。
豆包 / 腾讯 / 讯飞都走这一层，不再各写一遍 start/feed/stop。

生命周期归调用方：工厂只构造会话，start() 只由调用方调一次；重复 start 直接返回，
不会再建第二个音频队列消费者。正常收尾、远端关流、协议错误和握手异常都会把
closed 置真，并叫醒等队列/等停止的线程。

关闭路径全部有上限：发送侧卡在背压里会被取消，EOS 和最终终句各有超时，
WebSocket 关闭也带超时，所以 stop() 之后的会话线程不会无限泄漏。
"""
from __future__ import annotations

import asyncio
import queue
import threading

import aiohttp

#: 建连超时（秒）
CONNECT_TIMEOUT = 10.0
#: 收尾帧超时（秒）：背压/半关连接时不能永远卡在 send
EOS_TIMEOUT = 2.0
#: stop 之后给发送侧排空已入队音频的时间（秒）
SEND_LINGER = 1.0
#: stop 之后等终句的上限（秒）
DRAIN_TIMEOUT = 4.0
#: WebSocket 关闭超时（秒）
CLOSE_TIMEOUT = 2.0
#: join() 默认值：覆盖发送排空 + EOS + 终句等待 + 关闭
JOIN_TIMEOUT = SEND_LINGER + EOS_TIMEOUT + DRAIN_TIMEOUT + CLOSE_TIMEOUT + 1.0


class StreamSession:
    name = "流式"

    def __init__(self, *, on_partial=None, on_final=None, on_error=None, log=print,
                 tag: str = "麦克风"):
        self._on_partial = on_partial
        self._on_final = on_final
        self._on_error = on_error
        self._log = log
        self._queue: queue.Queue = queue.Queue()
        self._ready = threading.Event()
        self._connected = threading.Event()
        self._start_error = ""
        self._start_finished = threading.Event()
        self._closed = threading.Event()
        self._thread: threading.Thread | None = None
        self._last_final = ""
        self._tag = tag
        self._start_lock = threading.Lock()
        self._started = False
        #: 调用方明确 stop（区别于连接自己断开）
        self._stop_requested = threading.Event()
        #: 任何原因的会话结束：用来叫醒等 stop 的辅助线程
        self._terminated = threading.Event()
        self._wake_lock = threading.Lock()
        self._woken = False
        self._error_lock = threading.Lock()
        self._error_reported = False

    # ---- 对外三个动作 ----
    def start(self, timeout: float = 10.0) -> None:
        """建连；失败抛异常，调用方据此回退到 VAD + 整段识别。

        重复调用直接返回：一条会话只允许一个音频队列消费者，第二次 start 不能再开
        一条连接（`mic_listen` / `desktop_listen` 都在拿到会话后会调一次 start）。
        """
        with self._start_lock:
            if self._closed.is_set():
                raise RuntimeError(f"{self.name}已经关闭，不能重新 start")
            if self._started:
                return
            self._started = True
            self._thread = threading.Thread(target=self._run, name=self.name, daemon=True)
            self._thread.start()
        if not self._ready.wait(timeout):
            self._shutdown()
            raise RuntimeError(f"{self.name}连接超时")
        if self._closed.is_set():
            # 可能是 stop，也可能是握手异常：等 _run 把 _start_error 落下来
            self._start_finished.wait(1.0)
        if self._start_error:
            self._shutdown()
            raise RuntimeError(self._start_error)
        if self._closed.is_set():
            # stop/远端在握手期间就结束了会话，不能把“已关闭”当成功启动
            raise RuntimeError(f"{self.name}在启动过程中已关闭")

    def feed(self, pcm: bytes) -> None:
        if pcm and not self._closed.is_set():
            self._queue.put(bytes(pcm))

    def stop(self) -> None:
        """主动收尾；可重复调用，只有第一次会往队列塞唤醒哨兵。"""
        self._stop_requested.set()
        self._shutdown()

    def join(self, timeout: float = JOIN_TIMEOUT) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def is_closed(self) -> bool:
        """会话是否已结束（服务端关流/报错/主动 stop 后为 True，调用方该重建一个）。"""
        return self._closed.is_set()

    # ---- 子类钩子 ----
    async def _open(self) -> tuple[str, dict]:
        raise NotImplementedError

    async def _handshake(self, ws) -> None:
        """建连后的第一帧；服务端拒绝就 raise。"""

    async def _send_audio(self, ws, chunk: bytes) -> None:
        await ws.send_bytes(chunk)

    async def _send_eos(self, ws) -> None:
        """收尾帧（有的协议不用发）。"""

    async def _handle(self, message) -> bool:
        """处理一帧；返回真值表示接收到此为止（远端结束或已经报过错）。"""
        raise NotImplementedError

    # ---- 公共 ----
    def _emit_partial(self, text: str) -> None:
        if text and callable(self._on_partial):
            self._on_partial(text)

    def _emit_final(self, text: str) -> None:
        if not text or text == self._last_final:
            return
        self._last_final = text
        if callable(self._on_final):
            self._on_final(text)

    def _notify_error(self, error) -> None:
        """on_error 最多上报一次：服务端错误帧和连接错误经常是一件事的两种表现。"""
        with self._error_lock:
            if self._error_reported:
                return
            self._error_reported = True
        if callable(self._on_error):
            self._on_error(error)

    def _fail(self, message: str) -> None:
        self._log(f"[{self._tag}] {self.name}报错：{message}")
        self._notify_error(message)

    def _shutdown(self) -> None:
        """标记会话结束并叫醒发送/等待线程；可重复调用，只唤醒一次。"""
        self._closed.set()
        self._terminated.set()
        # 握手还没完成时也要叫醒 start()，否则 stop() 后它要干等到超时
        self._ready.set()
        with self._wake_lock:
            if self._woken:
                return
            self._woken = True
        self._queue.put(None)

    def _run(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as error:  # noqa: BLE001 - 线程里的异常要交回 start()/on_error
            if not self._connected.is_set():
                self._start_error = f"{type(error).__name__}: {str(error)[:120]}"
            elif self._stop_requested.is_set():
                # 正常 stop 与远端关流的竞态：只记日志，不误报 on_error
                self._log(f"[{self._tag}] {self.name}关闭时中断："
                          f"{type(error).__name__} {str(error)[:100]}")
            else:
                self._log(f"[{self._tag}] {self.name}断开：{type(error).__name__} {str(error)[:100]}")
                self._notify_error(error)
        finally:
            self._ready.set()
            self._shutdown()
            self._start_finished.set()

    async def _main(self) -> None:
        tasks: list[asyncio.Task] = []
        try:
            url, headers = await self._open()
            timeout = aiohttp.ClientTimeout(total=None, sock_connect=CONNECT_TIMEOUT)
            async with (aiohttp.ClientSession(timeout=timeout) as http,
                        http.ws_connect(url, headers=headers, max_msg_size=0,
                                        timeout=aiohttp.ClientWSTimeout(
                                            ws_close=CLOSE_TIMEOUT)) as ws):
                # 单独等结束：发送侧可能卡在背压里，握手也可能一直不返回
                stopper = asyncio.create_task(asyncio.to_thread(self._terminated.wait))
                tasks.append(stopper)
                handshake = asyncio.create_task(self._handshake(ws))
                tasks.append(handshake)
                done, _ = await asyncio.wait(
                    {handshake, stopper}, return_when=asyncio.FIRST_COMPLETED)
                if stopper in done:
                    return
                handshake.result()
                if self._closed.is_set():
                    return
                self._connected.set()
                self._ready.set()
                receiver = asyncio.create_task(self._receive(ws))
                tasks.append(receiver)
                sender = asyncio.create_task(self._send_loop(ws))
                tasks.append(sender)
                done, _ = await asyncio.wait(
                    {receiver, sender, stopper}, return_when=asyncio.FIRST_COMPLETED)
                if self._stop_requested.is_set() or stopper in done:
                    await self._graceful_stop(ws, sender, receiver)
                elif receiver in done:
                    # 远端关流/接收错误：发送侧不必再等队列
                    receiver.result()
                else:
                    # 发送侧自己结束（正常只有收尾哨兵）：按正常关闭处理
                    sender.result()
                    await self._graceful_stop(ws, sender, receiver)
        finally:
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            # 必须在 asyncio.run() 收线程池之前叫醒 queue.get / 等 stop 的线程
            self._shutdown()

    async def _graceful_stop(self, ws, sender, receiver) -> None:
        """主动 stop 的收尾：排空发送 → 发 EOS（有超时）→ 等终句（有上限）。"""
        if not sender.done():
            # 队列里的 None 在尾部：先给发送侧一点时间把已入队音频发完；
            # 卡在背压里超过 SEND_LINGER 才取消，不能让 stop 永远等下去。
            try:
                await asyncio.wait_for(asyncio.shield(sender), timeout=SEND_LINGER)
            except Exception:  # noqa: BLE001, S110 - 发送异常在下面统一记录
                pass
        if sender.done():
            if not sender.cancelled():
                error = sender.exception()
                if error is not None:
                    self._log(f"[{self._tag}] {self.name}收尾时发送已中断："
                              f"{type(error).__name__} {str(error)[:80]}")
        else:
            sender.cancel()
            await asyncio.gather(sender, return_exceptions=True)
        try:
            await asyncio.wait_for(self._send_eos(ws), timeout=EOS_TIMEOUT)
        except Exception as error:  # noqa: BLE001 - EOS 发不出去也要继续关
            self._log(f"[{self._tag}] {self.name}收尾帧未发出："
                      f"{type(error).__name__} {str(error)[:80]}")
        try:
            await asyncio.wait_for(receiver, timeout=DRAIN_TIMEOUT)
        except TimeoutError:
            self._log(f"[{self._tag}] {self.name}在 {DRAIN_TIMEOUT:g} 秒内"
                      "没等到终句，关闭")
            receiver.cancel()
        except Exception as error:  # noqa: BLE001 - 收尾期间的接收异常只记录，不误报
            self._log(f"[{self._tag}] {self.name}收尾时接收结束："
                      f"{type(error).__name__} {str(error)[:80]}")
            receiver.cancel()

    async def _send_loop(self, ws) -> None:
        loop = asyncio.get_running_loop()
        while True:
            chunk = await loop.run_in_executor(None, self._queue.get)
            if chunk is None:
                return
            await self._send_audio(ws, chunk)

    async def _receive(self, ws) -> None:
        async for message in ws:
            if message.type == aiohttp.WSMsgType.ERROR:
                detail = getattr(message, "data", "")
                raise RuntimeError(f"WebSocket 错误：{str(detail)[:120]}")
            if message.type in (aiohttp.WSMsgType.CLOSE,
                                aiohttp.WSMsgType.CLOSING,
                                aiohttp.WSMsgType.CLOSED):
                return
            if await self._handle(message):
                return
