"""Windows 进程回环采集：只旁路复制**某一个进程**的声音，不动任何系统设置。

为什么需要它（2026-11-12 用户需求）：
「我打游戏时要能听到游戏声、音乐声、电脑上所有声音，但桌宠只听见我指定的那个应用。
这样它能给我做解说，又不会被音乐和其它声音干扰。」

- 虚拟声卡是「把声音**搬进**线里」，用户自己就听不见了（除非再开侦听、还会延迟+重复），
  所以那条路被否掉了；
- 进程回环（`AUDIOCLIENT_PROCESS_LOOPBACK`，Win10 2004 / build 19041+）是**旁路复制**：
  声音照常从耳机出来，我们额外拿一份——这正是需要的语义。

本机实测（Win11 26300，2026-11-12）：
- 目标进程 1kHz 幅度 7150，同时另一个进程放 3kHz 幅度 0.2（约 3 万倍差），两路都正常外放；
- 浏览器（Edge）视频 12 秒 → 识别 1.02 秒出文本，抓的是视频内容；
- **`Initialize` 只接受 48kHz / 16bit / 双声道 + `LOOPBACK|EVENTCALLBACK`**：
  32 位浮点、44.1kHz 都会被 `E_INVALIDARG` 拒（实测枚举过 4 组组合）。

坑记录：
- 不 `CoInitializeEx(MTA)` 直接调 `ActivateAudioInterfaceAsync` → `0x800401F0`；
- 回调对象不响应 `IAgileObject` → `0x8000000E`（E_ILLEGAL_METHOD_CALL）。
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import threading
import time

from logger import get_logger

log = get_logger("ploopback")

ole32 = ctypes.OleDLL("ole32")
mmdevapi = ctypes.WinDLL("mmdevapi")
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

SAMPLE_RATE = 48000
CHANNELS = 2
BLOCK_FRAMES = 4800          # 0.1 秒一块，和 soundcard 那边一致


# ---------------------------------------------------------------- COM 基础类型
class GUID(ctypes.Structure):
    _fields_ = [("Data1", wt.DWORD), ("Data2", wt.WORD), ("Data3", wt.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


def _guid(text: str) -> GUID:
    out = GUID()
    ole32.CLSIDFromString(ctypes.c_wchar_p(text), ctypes.byref(out))
    return out


IID_IAudioClient = _guid("{1CB9AD4C-DBFA-4c32-B178-C2F568A703B2}")
IID_IAudioCaptureClient = _guid("{C8ADBD64-E71E-48a0-A4DE-185C395CD317}")
IID_IUnknown = _guid("{00000000-0000-0000-C000-000000000046}")
IID_IHandler = _guid("{41D949AB-9862-444A-80F6-C261334DA5EB}")
IID_IAgileObject = _guid("{94EA2B94-E9CC-49E0-C0FF-EE64CA8F5B90}")


class WAVEFORMATEX(ctypes.Structure):
    _fields_ = [("wFormatTag", wt.WORD), ("nChannels", wt.WORD),
                ("nSamplesPerSec", wt.DWORD), ("nAvgBytesPerSec", wt.DWORD),
                ("nBlockAlign", wt.WORD), ("wBitsPerSample", wt.WORD),
                ("cbSize", wt.WORD)]


class WAVEFORMATEXTENSIBLE(ctypes.Structure):
    _fields_ = [("Format", WAVEFORMATEX), ("wValidBitsPerSample", wt.WORD),
                ("dwChannelMask", wt.DWORD), ("SubFormat", GUID)]


class PROCESS_LOOPBACK_PARAMS(ctypes.Structure):
    _fields_ = [("TargetProcessId", wt.DWORD), ("ProcessLoopbackMode", ctypes.c_int)]


class ACTIVATION_PARAMS(ctypes.Structure):
    class _Union(ctypes.Union):
        _fields_ = [("processLoopbackParams", PROCESS_LOOPBACK_PARAMS)]

    _anonymous_ = ("u",)
    _fields_ = [("ActivationType", ctypes.c_int), ("u", _Union)]


class BLOB(ctypes.Structure):
    _fields_ = [("cbSize", wt.ULONG), ("pBlobData", ctypes.c_void_p)]


class PROPVARIANT(ctypes.Structure):
    _fields_ = [("vt", ctypes.c_ushort), ("r1", ctypes.c_ushort),
                ("r2", ctypes.c_ushort), ("r3", ctypes.c_ushort), ("blob", BLOB)]


QI_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(GUID),
                           ctypes.POINTER(ctypes.c_void_p))
AR_FN = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
AC_FN = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)


class _HandlerVtbl(ctypes.Structure):
    _fields_ = [("QueryInterface", QI_FN), ("AddRef", AR_FN), ("Release", AR_FN),
                ("ActivateCompleted", AC_FN)]


class _Handler(ctypes.Structure):
    _fields_ = [("vtbl", ctypes.POINTER(_HandlerVtbl)), ("refs", ctypes.c_ulong),
                ("event", wt.HANDLE), ("operation", ctypes.c_void_p)]


_keepalive: list = []


def _make_handler() -> _Handler:
    handler = _Handler()
    vtbl = _HandlerVtbl()

    def _qi(this, riid, out):
        target = ctypes.cast(this, ctypes.POINTER(_Handler)).contents
        if riid and riid.contents.Data1 in (IID_IUnknown.Data1, IID_IHandler.Data1,
                                            IID_IAgileObject.Data1):
            target.refs += 1
            out[0] = this
            return 0
        out[0] = None
        return -2147467262  # E_NOINTERFACE

    def _add(this):
        target = ctypes.cast(this, ctypes.POINTER(_Handler)).contents
        target.refs += 1
        return target.refs

    def _release(this):
        target = ctypes.cast(this, ctypes.POINTER(_Handler)).contents
        target.refs = max(0, target.refs - 1)
        return target.refs

    def _completed(this, _operation):
        target = ctypes.cast(this, ctypes.POINTER(_Handler)).contents
        kernel32.SetEvent(target.event)
        return 0

    vtbl.QueryInterface = QI_FN(_qi)
    vtbl.AddRef = AR_FN(_add)
    vtbl.Release = AR_FN(_release)
    vtbl.ActivateCompleted = AC_FN(_completed)
    handler.vtbl = ctypes.pointer(vtbl)
    handler.refs = 1
    handler.event = kernel32.CreateEventW(None, False, False, None)
    _keepalive.append((handler, vtbl))
    return handler


def _call(this, index: int, argtypes):
    """按 vtable 下标直接调用（不写完整接口定义）。"""
    vtbl = ctypes.cast(this, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtbl[index])


_COM_READY = {"done": False}
_COM_LOCK = threading.Lock()


def _ensure_com() -> None:
    with _COM_LOCK:
        if _COM_READY["done"]:
            return
        hr = ole32.CoInitializeEx(None, 2)   # COINIT_MULTITHREADED
        if hr not in (0, 1):                 # S_OK / S_FALSE（已经初始化过也算成功）
            raise OSError(f"CoInitializeEx 失败 0x{hr & 0xFFFFFFFF:08X}")
        _COM_READY["done"] = True


def _activate(pid: int) -> ctypes.c_void_p:
    """激活针对某个进程的 IAudioClient（进程回环）。"""
    params = ACTIVATION_PARAMS()
    params.ActivationType = 1                     # PROCESS_LOOPBACK
    params.processLoopbackParams.TargetProcessId = int(pid)
    params.processLoopbackParams.ProcessLoopbackMode = 0   # INCLUDE_TARGET_PROCESS_TREE

    prop = PROPVARIANT()
    prop.vt = 65                                  # VT_BLOB
    prop.blob.cbSize = ctypes.sizeof(params)
    prop.blob.pBlobData = ctypes.cast(ctypes.byref(params), ctypes.c_void_p)

    handler = _make_handler()
    operation = ctypes.c_void_p()
    fn = mmdevapi.ActivateAudioInterfaceAsync
    fn.restype = ctypes.c_long
    fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(GUID), ctypes.POINTER(PROPVARIANT),
                   ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    hr = fn("VAD\\Process_Loopback", ctypes.byref(IID_IAudioClient), ctypes.byref(prop),
            ctypes.cast(ctypes.byref(handler), ctypes.c_void_p), ctypes.byref(operation))
    if hr < 0:
        raise OSError(f"ActivateAudioInterfaceAsync 失败 0x{hr & 0xFFFFFFFF:08X}")
    if kernel32.WaitForSingleObject(handler.event, 5000) != 0:
        raise OSError("等 ActivateCompleted 超时（目标进程可能已退出）")

    op = ctypes.c_void_p(handler.operation) if not operation else operation
    result = ctypes.c_long()
    unknown = ctypes.c_void_p()
    _call(op, 3, [ctypes.POINTER(ctypes.c_long), ctypes.POINTER(ctypes.c_void_p)])(
        op, ctypes.byref(result), ctypes.byref(unknown))
    if result.value < 0:
        raise OSError(f"GetActivateResult 失败 0x{result.value & 0xFFFFFFFF:08X}")
    return unknown


class ProcessLoopback:
    """某进程的音频流：接口做成和 soundcard 的 recorder 一样，调用方不用改。

    用法：
        with ProcessLoopback(pid).recorder(samplerate=48000, channels=2) as rec:
            block = rec.record(numframes=4800)     # (4800, 2) float32
    """

    def __init__(self, pid: int, name: str = "") -> None:
        self.pid = int(pid)
        self.name = name or str(pid)
        self._client = ctypes.c_void_p()
        self._capture = ctypes.c_void_p()
        self._opened = False
        self._buffer = None
        self._pending: list = []

    # ------------------------------------------------------------ 打开/关闭
    def open(self) -> ProcessLoopback:
        _ensure_com()
        unknown = _activate(self.pid)
        client = ctypes.c_void_p()
        hr = _call(unknown, 0, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)])(
            unknown, ctypes.byref(IID_IAudioClient), ctypes.byref(client))
        if hr < 0:
            raise OSError(f"取 IAudioClient 失败 0x{hr & 0xFFFFFFFF:08X}")

        fmt = WAVEFORMATEXTENSIBLE()
        fmt.Format.wFormatTag = 1                 # PCM：进程回环只认这一种（实测）
        fmt.Format.nChannels = CHANNELS
        fmt.Format.nSamplesPerSec = SAMPLE_RATE
        fmt.Format.wBitsPerSample = 16
        fmt.Format.nBlockAlign = CHANNELS * 2
        fmt.Format.nAvgBytesPerSec = SAMPLE_RATE * CHANNELS * 2
        fmt.Format.cbSize = 0

        LOOPBACK = 0x00020000
        EVENTCALLBACK = 0x00040000
        hr = _call(client, 3, [ctypes.c_int, wt.DWORD, ctypes.c_longlong,
                               ctypes.c_longlong, ctypes.c_void_p, ctypes.c_void_p])(
            client, 0, LOOPBACK | EVENTCALLBACK, 2_000_000, 0,
            ctypes.cast(ctypes.byref(fmt), ctypes.c_void_p), None)
        if hr < 0:
            raise OSError(f"Initialize 失败 0x{hr & 0xFFFFFFFF:08X}")

        capture = ctypes.c_void_p()
        hr = _call(client, 14, [ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p)])(
            client, ctypes.byref(IID_IAudioCaptureClient), ctypes.byref(capture))
        if hr < 0:
            raise OSError(f"取 IAudioCaptureClient 失败 0x{hr & 0xFFFFFFFF:08X}")
        if _call(client, 10, [])(client) < 0:
            raise OSError("Start 失败")
        self._client = client
        self._capture = capture
        self._opened = True
        return self

    def close(self) -> None:
        if self._opened and self._client:
            try:
                _call(self._client, 11, [])(self._client)   # Stop
            except Exception:  # noqa: BLE001, S110 - 关闭失败不该影响别人
                pass
        self._opened = False
        self._client = ctypes.c_void_p()
        self._capture = ctypes.c_void_p()
        self._pending = []

    def __enter__(self) -> ProcessLoopback:  # noqa: PYI034 - 返回 self 是运行期事实，不引入 Self
        return self

    def __exit__(self, *exc) -> bool:
        self.close()
        return False

    # ------------------------------------------------------------ 读音频
    def _drain(self) -> None:
        """把已经在缓冲里的包都取出来，按到达顺序排好。"""
        import numpy as np

        pending = wt.UINT()
        while True:
            _call(self._capture, 5, [ctypes.POINTER(wt.UINT)])(
                self._capture, ctypes.byref(pending))
            if not pending.value:
                return
            data = ctypes.c_void_p()
            frames = wt.UINT()
            flags = wt.DWORD()
            devpos = ctypes.c_uint64()
            qpc = ctypes.c_uint64()
            _call(self._capture, 3, [ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(wt.UINT),
                                     ctypes.POINTER(wt.DWORD), ctypes.POINTER(ctypes.c_uint64),
                                     ctypes.POINTER(ctypes.c_uint64)])(
                self._capture, ctypes.byref(data), ctypes.byref(frames), ctypes.byref(flags),
                ctypes.byref(devpos), ctypes.byref(qpc))
            if frames.value and data.value:
                raw = ctypes.string_at(data, frames.value * CHANNELS * 2)
                block = np.frombuffer(raw, dtype=np.int16).reshape(-1, CHANNELS)
                if not flags.value & 0x00000002:      # AUDCLNT_BUFFERFLAGS_SILENT
                    self._pending.append(block.astype(np.float32) / 32768.0)
            _call(self._capture, 4, [wt.UINT])(self._capture, frames.value)

    def read(self, numframes: int = BLOCK_FRAMES, timeout: float = 1.5):
        """读一块音频；超时返回 None（调用方据此判断假死）。"""
        import numpy as np

        deadline = time.time() + timeout
        while True:
            self._drain()
            if self._pending:
                first = self._pending[0]
                if len(first) >= numframes:
                    head, rest = first[:numframes], first[numframes:]
                    if len(rest):
                        self._pending[0] = rest
                    else:
                        self._pending.pop(0)
                    return np.ascontiguousarray(head, dtype=np.float32)
                if len(self._pending) > 1:
                    merged = np.concatenate(self._pending, axis=0)
                    self._pending = [merged]
                    continue
            if time.time() >= deadline:
                return None
            time.sleep(0.02)

    # ------------------------------------------------------------ 兼容 soundcard
    def recorder(self, **_kwargs):
        """和 `soundcard` 的 `recorder()` 同形状：`with dev.recorder(...) as rec: rec.record(n)`。"""
        if not self._opened:
            self.open()
        return _Recorder(self)


class _Recorder:
    def __init__(self, loop: ProcessLoopback) -> None:
        self._loop = loop

    def __enter__(self) -> _Recorder:  # noqa: PYI034 - 同上
        return self

    def __exit__(self, *exc) -> bool:
        self._loop.close()
        return False

    def record(self, numframes: int = BLOCK_FRAMES):
        """取一块；超过 1.5 秒没数据就抛 TimeoutError，让上层按「设备假死」重连。"""
        block = self._loop.read(numframes, timeout=1.5)
        if block is None:
            raise TimeoutError(f"{self._loop.name} 进程回环没有数据（进程可能已退出）")
        return block


# ---------------------------------------------------------------- 列正在出声的程序
#: 这些是系统自身的音频宿主，列出来只会干扰选择
_SKIP_SUFFIXES = ("systemsettings", "audiosrv", "svchost")


_FRIENDLY_CACHE: dict[str, str] = {}


def _file_description(path: str) -> str:
    """读 exe 版本信息，返回应用真名（如 Microsoft Edge）；读不到返回空串。"""
    if not path:
        return ""
    cached = _FRIENDLY_CACHE.get(path)
    if cached is not None:
        return cached
    text = ""
    try:
        import struct

        version = ctypes.windll.version
        size = version.GetFileVersionInfoSizeW(path, None)
        if size:
            buffer = ctypes.create_string_buffer(size)
            if version.GetFileVersionInfoW(path, 0, size, buffer):
                pointer = ctypes.c_void_p()
                length = ctypes.c_uint()
                if version.VerQueryValueW(buffer, "\\VarFileInfo\\Translation",
                                          ctypes.byref(pointer), ctypes.byref(length)):
                    lang, codepage = struct.unpack("<HH", ctypes.string_at(pointer, 4))
                    for key in ("FileDescription", "ProductName"):
                        sub = f"\\StringFileInfo\\{lang:04x}{codepage:04x}\\{key}"
                        if version.VerQueryValueW(buffer, sub, ctypes.byref(pointer),
                                                  ctypes.byref(length)):
                            value = ctypes.wstring_at(pointer, length.value).strip()
                            if value:
                                text = value
                                break
    except Exception:  # noqa: BLE001 - 读不到就用进程名，不影响选择
        text = ""
    _FRIENDLY_CACHE[path] = text
    return text


def friendly_name(pid: int, stem: str) -> str:
    """给人看的应用名：优先 exe 版本信息，取不到退回进程名。"""
    path = ""
    try:
        import psutil

        path = psutil.Process(int(pid)).exe() or ""
    except Exception:  # noqa: BLE001 - 权限不够/进程已退出
        path = ""
    return _file_description(path) or stem


def _label(pid: int, stem: str) -> str:
    """下拉里显示的文本：Microsoft Edge（msedge）；认不出名字就只显示进程名。"""
    friendly = friendly_name(pid, stem)
    if friendly.lower() == stem.lower():
        return stem
    return f"{friendly}（{stem}）"


def list_audio_processes() -> list[dict]:
    """列出**有音频会话**的程序：pid / 进程名（不含 .exe）/ 完整 exe 名 / 会话状态。

    用 pycaw 的音频会话枚举——它列的是「真正开过声音」的进程，比列所有进程准：
    Edge 的窗口进程和音频进程不是一个 PID，只有会话枚举才拿得到出声那个。

    **不给峰值排序**：`IAudioMeterInformation.GetPeakValue()` 在这里拿到的是设备级峰值，
    同一设备上所有会话都是同一个数（实测 4 个进程全是 0.180），拿它排序等于随机。
    要判断「谁真的在响」，只能真采一段——那是选择器里点「试听」才干的事，不该在列表里做。
    """
    found: dict[str, dict] = {}
    try:
        from pycaw.utils import AudioUtilities
    except Exception as error:  # noqa: BLE001 - 没有 pycaw 就返回空表，界面提示装依赖
        log.warning("列音频会话失败（没装 pycaw）：%s", error)
        return []
    try:
        sessions = AudioUtilities.GetAllSessions()
    except Exception as error:  # noqa: BLE001 - 枚举失败要能看见
        log.warning("枚举音频会话失败：%s", error)
        return []
    for session in sessions:
        process = session.Process
        if process is None:
            continue
        try:
            name = str(process.name() or "")
            pid = int(process.pid)
        except Exception:  # noqa: BLE001, S112 - 进程已退出就跳过（下一个会话接着看）
            continue
        stem = name.lower().replace(".exe", "")
        if not stem or any(stem.startswith(one) for one in _SKIP_SUFFIXES):
            continue
        state = int(session.State)
        current = found.get(stem)
        # 同名多个时：优先「正在出声」的那个，其余保留首个
        if current is None or (state == 1 and current["state"] != 1):
            found[stem] = {"pid": pid, "name": stem, "exe": name, "state": state,
                           "label": _label(pid, stem)}
    return sorted(found.values(), key=lambda one: (one["state"] != 1, one["name"]))


def _all_processes() -> list[dict]:
    """列出所有进程的 (pid, name, exe)；psutil 不可用时返回空表。"""
    try:
        import psutil

        rows = []
        for process in psutil.process_iter(["name", "exe", "pid"]):
            rows.append({"pid": int(process.info.get("pid") or 0),
                         "name": str(process.info.get("name") or ""),
                         "exe": str(process.info.get("exe") or "")})
        return rows
    except Exception:  # noqa: BLE001 - 列不出来就当没有
        return []


def window_pids() -> set[int]:
    """有可见顶层窗口的进程号集合（用来判断「这是个用户在用的程序」）。"""
    pids: set[int] = set()
    try:
        user32 = ctypes.windll.user32
        WNDENUMPROC = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)

        def _proc(hwnd, _lparam):
            if not user32.IsWindowVisible(hwnd):
                return True
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                owner = wt.DWORD(0)
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
                if owner.value:
                    pids.add(int(owner.value))
            return True

        user32.EnumWindows(WNDENUMPROC(_proc), 0)
    except Exception:  # noqa: BLE001 - 拿不到窗口就退化成只用「正在出声」的列表
        return pids
    return pids


def list_apps() -> list[dict]:
    """给「电脑声音应用」下拉用的应用清单。

    取 **正在出声的程序 ∪ 有可见窗口的程序**：用户想选 Edge 时它常常是暂停的，
    只按音频会话列会「怎么都选不到」（2026-11-12 用户反馈）。
    同一个 exe 只留一条，用 exe 完整路径去重。
    """
    audible = {one["name"] for one in list_audio_processes()}
    visible = window_pids()
    rows: dict[str, dict] = {}
    for one in _all_processes():
        stem = one["name"].lower().replace(".exe", "")
        exe = one["exe"]
        if not stem or not exe or not exe.lower().endswith(".exe"):
            continue
        if any(stem.startswith(skip) for skip in _SKIP_SUFFIXES):
            continue
        if stem not in audible and one["pid"] not in visible:
            continue
        key = exe.lower()
        if key in rows:
            rows[key]["audible"] = rows[key]["audible"] or stem in audible
            continue
        rows[key] = {"name": stem, "exe": exe, "audible": stem in audible,
                     "label": _label(one["pid"], stem)}
    return sorted(rows.values(), key=lambda item: (not item["audible"], item["label"]))


def find_audio_pid(name: str) -> int:
    """找**正在出声**的那个进程号（只认音频会话 state=1）。

    为什么不能按进程树抓：Edge/Chrome 的音频进程和主进程**没有父子关系**（实测主进程
    子进程数 0，出声的是另一个 msedge.exe），按树抓会一个包都收不到还不报错。
    按音频会话 PID 抓才准；这个 PID 每次播放都可能变，所以每次开会话前重新解析。
    """
    key = str(name or "").strip().lower().replace(".exe", "")
    if not key:
        return 0
    for one in list_audio_processes():
        if one["name"] == key and one["state"] == 1:
            return int(one["pid"])
    return 0


