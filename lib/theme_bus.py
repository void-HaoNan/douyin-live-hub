"""主题色广播：让所有窗口在同一刻换色，而不是各自等 40ms / 400ms / 1s 的轮询。

数据仍然只有一份 `data/theme.json`（`lib/theme.py` 按 mtime_ns+size 读）；广播只负责
「现在变了」这个通知：控制台 `apply_theme()` 写完盘后，向属于本应用的 Qt 顶层窗口
`PostMessage(WM_APP+0x51)`，收到消息的窗口立刻重读主题并重绘。

为什么不用 QFileSystemWatcher：每个窗口都要建一个；Windows 上文件事件还要等目录缓存刷新，
实测几十到几百毫秒不等；Qt 的 `nativeEvent` 能直接处理自定义消息，是即时的。

PID 过滤：只发给当前进程、register_process() 注册过的进程、以及本程序拉起的子进程 /
同一打包 exe。OBS、浏览器这类无关进程即使也有 Qt 窗口，也不会收到消息。

用法：
- 发：控制台 `apply_theme()` 末尾 `theme_bus.broadcast(reason="app")`；
- 系统色变化：先解析真实系统，再 `theme_bus.broadcast(reason="system")`；
- 收：窗口类里重写 `nativeEvent`，用 `theme_bus.is_theme_message(message)` 判断，
  需要区分来源时用 `theme_bus.message_reason(message)`。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading

from lib import theme

#: WM_APP + 0x51：自定义「主题变了」消息（只在本机窗口之间用）
WM_THEME = 0x8000 + 0x51

REASON_APP = "app"
REASON_SYSTEM = "system"
REASON_APP_CODE = 1
REASON_SYSTEM_CODE = 2
REASON_CODES = {REASON_APP: REASON_APP_CODE, REASON_SYSTEM: REASON_SYSTEM_CODE}

#: 和 lib.theme 同一个注册表读取入口；测试里不要改注册表，只允许注入/替换函数。
def read_system_dark() -> bool:
    return bool(theme.read_system_dark())


def system_mode() -> str:
    return "dark" if read_system_dark() else "light"

_u = ctypes.windll.user32
_EnumProc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
_registered: set[int] = {os.getpid()}
_register_lock = threading.RLock()


def register_process(pid: int | None = None) -> int:
    """把某个窗口进程加入广播白名单；不传 PID 就是当前进程。"""
    if pid is None:
        value = os.getpid()
    else:
        try:
            value = int(pid)
        except (TypeError, ValueError):
            return 0
    if value > 0:
        with _register_lock:
            _registered.add(value)
    return value


def unregister_process(pid: int | None = None) -> bool:
    if pid is None:
        value = os.getpid()
    else:
        try:
            value = int(pid)
        except (TypeError, ValueError):
            return False
    with _register_lock:
        if value in _registered:
            _registered.remove(value)
            return True
    return False


def registered_processes() -> tuple[int, ...]:
    with _register_lock:
        return tuple(sorted(_registered))


def clear_registered_processes() -> None:
    """主要给测试用；正常运行时至少保留当前进程。"""
    with _register_lock:
        _registered.clear()


def normalize_reason(reason) -> str:
    value = str(reason or "").strip().lower()
    if value in ("system", "windows", "os", "系统"):
        return REASON_SYSTEM
    return REASON_APP


def _process_info(pid: int):
    try:
        import psutil

        proc = psutil.Process(pid)
        return int(proc.ppid()), str(proc.name() or "").lower(), tuple(proc.cmdline() or ())
    except Exception:  # noqa: BLE001 - 进程可能刚好退出，拿不到就不允许
        return None


def _is_companion(pid: int) -> bool:
    info = _process_info(pid)
    if info is None:
        return False
    parent, name, cmdline = info
    if parent == os.getpid():
        return True
    command = " ".join(cmdline)
    if f"--parent {os.getpid()}" in command:
        return True
    # 控制台重开后，旧悬浮窗的 --parent 可能已经失效；按本项目脚本名认回来，
    # 但仍然排除 OBS / 浏览器这类无关进程。
    if any(marker in command for marker in (
            "player_float.py", "对话面板.py", "live_overlay.py", "控制台.py")):
        return True
    current = os.path.basename(sys.executable).lower()
    # 打包版每个窗口可能都是同一个 exe；python.exe 太宽泛，不靠它放行。
    return bool(name and name == current and name not in ("python.exe", "pythonw.exe"))


def process_allowed(pid: int) -> bool:
    """这个 PID 的窗口能不能收主题广播。"""
    try:
        value = int(pid)
    except (TypeError, ValueError):
        return False
    if value <= 0:
        return False
    if value == os.getpid():
        return True
    with _register_lock:
        if value in _registered:
            return True
    return _is_companion(value)


def window_pid(hwnd) -> int:
    """取窗口所属进程 PID；无效句柄返回 0，不抛异常。"""
    try:
        pointer = int(hwnd)
    except (TypeError, ValueError):
        return 0
    if pointer <= 0:
        return 0
    try:
        pid = wt.DWORD(0)
        _u.GetWindowThreadProcessId(wt.HWND(pointer), ctypes.byref(pid))
        return int(pid.value)
    except Exception:  # noqa: BLE001 - 指针/窗口失效时当作没有 PID
        return 0


def message_id(message) -> int:
    """从 Qt nativeEvent 给的 message 指针里取 win32 消息号（解析失败返回 0）。"""
    try:
        pointer = int(message)
    except (TypeError, ValueError):
        return 0
    if pointer <= 0:
        # 空指针不能直接交给 from_address：Windows 上会在访问字段时抛访问冲突
        return 0
    try:
        return int(wt.MSG.from_address(pointer).message)
    except Exception:  # noqa: BLE001 - 指针无效时当作「不是主题消息」
        return 0


def message_reason(message) -> str:
    """从消息 wParam 读来源：app / system；指针无效返回空串。"""
    try:
        pointer = int(message)
    except (TypeError, ValueError):
        return ""
    if pointer <= 0:
        return ""
    try:
        code = int(wt.MSG.from_address(pointer).wParam)
    except Exception:  # noqa: BLE001
        return ""
    if code == REASON_SYSTEM_CODE:
        return REASON_SYSTEM
    return REASON_APP


def is_theme_message(message) -> bool:
    return message_id(message) == WM_THEME


def qt_windows() -> list[tuple[int, str]]:
    """列出本机所有 Qt 顶层窗口 (hwnd, 标题)：控制台、悬浮窗、设置对话框都算。"""
    rows: list[tuple[int, str]] = []

    def collect(hwnd, _lparam):
        if not _u.IsWindow(hwnd):
            return True
        cls = ctypes.create_unicode_buffer(256)
        _u.GetClassNameW(hwnd, cls, 256)
        if not cls.value.startswith("Qt"):
            return True
        title = ctypes.create_unicode_buffer(256)
        _u.GetWindowTextW(hwnd, title, 256)
        if title.value:
            rows.append((hwnd, title.value))
        return True

    try:
        _u.EnumWindows(_EnumProc(collect), 0)
    except Exception:  # noqa: BLE001 - 枚举失败时当作没有窗口
        return []
    return rows


def _post(hwnd: int, reason_code: int) -> bool:
    try:
        return bool(_u.PostMessageW(wt.HWND(int(hwnd)), WM_THEME,
                                    wt.WPARAM(int(reason_code)), wt.LPARAM(0)))
    except Exception:  # noqa: BLE001 - 单个窗口失效不能影响其它窗口
        return False


def broadcast(reason=REASON_APP, pids=None) -> int:
    """给属于本应用的 Qt 顶层窗口发一次主题变更消息，返回成功发出的窗口数。

    pids 只给测试/特殊场景用；正常路径按 register_process + 父子进程过滤。
    """
    reason_name = normalize_reason(reason)
    reason_code = REASON_CODES[reason_name]
    allowed = None
    if pids is not None:
        allowed = set()
        if isinstance(pids, int):
            pids = (pids,)
        for pid in pids:
            try:
                value = int(pid)
            except (TypeError, ValueError):
                continue
            if value > 0:
                allowed.add(value)
    sent = 0
    try:
        windows = qt_windows()
    except Exception:  # noqa: BLE001 - 枚举失败时静默返回 0
        return 0
    for hwnd, _title in windows:
        try:
            pid = window_pid(hwnd)
            if allowed is not None:
                if pid not in allowed:
                    continue
            elif not process_allowed(pid):
                continue
            if _post(hwnd, reason_code):
                sent += 1
        except Exception:  # noqa: BLE001, S112 - 单个窗口解析失败继续下一个
            continue
    return sent


def watch_system(callback=None, parent=None, interval_ms: int = 2000):
    """可选入口：系统深浅色变化后先读真实注册表，再回调并广播 reason=system。"""
    return theme.install_system_watcher(callback, parent, interval_ms)


install_system_watcher = watch_system
