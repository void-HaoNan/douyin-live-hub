"""游戏模式：什么时候算「在打游戏」，这时候该禁掉哪些抢显卡的活。

2026-11-05 重构：以前「游戏模式」只是解说用的一套配置（选游戏、开关解说），
和点歌/翻唱完全是两条线——打游戏时点一首翻唱，RVC 照样跑，显卡被抢，游戏掉帧、
解说也跟着卡。现在把「游戏模式」提成一个统一的判断：

- 翻唱（RVC / 副歌切片）在游戏模式下**禁用**：点歌退回原唱，不占显卡；
- TTS 语音服务**保持**：解说和语音回复都要用，不能停；
- 背景歌单照放：纯播放不占显卡。

判断依据（三者同时成立才算游戏模式）：
1. 「游戏解说」开关开着（控制台那一格）；
2. 选了游戏配置（game_profile）；
3. 游戏真的在跑：桥接数据新鲜，或者游戏窗口在。
"""
from __future__ import annotations

import time

from lib import game_profile, stardew_bridge

#: 游戏窗口进程名（和 screen_vision 那边保持一致）
GAME_PROCESS = {"stardew valley.exe", "stardewmoddingapi.exe"}


def _commentary_on() -> bool:
    """保留函数名给 snapshot()/测试用；2026-11-14 起游戏模式不再看解说开关。

    游戏模式 = 选了游戏 + 游戏在跑。解说已经并入统一上下文，不再单独开关。
    """
    return True


def game_window_present() -> bool:
    """有没有游戏窗口（不要求在前台：翻唱要不要跑和前台无关）。"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        found = {"yes": False}

        def proc_name(hwnd) -> str:
            pid = wintypes.DWORD()
            user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return ""
            try:
                buf = ctypes.create_unicode_buffer(1024)
                size = wintypes.DWORD(1024)
                kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size))
                return (buf.value or "").split("\\")[-1].lower()
            finally:
                kernel32.CloseHandle(handle)

        def callback(hwnd, _):
            if not user32.IsWindowVisible(hwnd):
                return True
            if proc_name(hwnd) in GAME_PROCESS:
                found["yes"] = True
                return False
            return True

        user32.EnumWindows(
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(callback), 0)
        return bool(found["yes"])
    except Exception:  # noqa: BLE001 - 查不到就当没开，别误禁
        return False


def game_running() -> bool:
    """游戏在跑：桥接数据新鲜（模组在写）或者游戏窗口在。"""
    return stardew_bridge.read() is not None or game_window_present()


def active() -> bool:
    """现在是不是游戏模式。"""
    return bool(_commentary_on() and game_profile.current() and game_running())


def cover_allowed() -> bool:
    """能不能跑翻唱（RVC）。游戏模式下禁止，别和游戏抢显卡。"""
    return not active()


def reason() -> str:
    """给界面/日志看的一句话说明。"""
    if not _commentary_on():
        return "解说没开"
    if not game_profile.current():
        return "没选游戏"
    if not game_running():
        return "游戏没在跑"
    return "游戏模式：翻唱先不跑，省显卡给你打游戏"


def snapshot() -> dict:
    """一次性返回判断细节，方便 /health 和调试。"""
    return {
        "commentary": _commentary_on(),
        "game_profile": bool(game_profile.current()),
        "game_running": game_running(),
        "active": active(),
        "cover_allowed": cover_allowed(),
        "reason": reason(),
        "at": time.time(),
    }
