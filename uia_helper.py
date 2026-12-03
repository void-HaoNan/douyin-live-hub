"""网易云界面控制小工具：state / playpause / next / prev。

单独进程跑，避免 UIA 的 COM 线程问题把主服务卡住。
"""

from __future__ import annotations

import json
import sys


def _window():
    """用 Win32 枚举网易云的顶层窗口，再用 UIA 包起来找播放按钮。"""
    import ctypes
    import psutil
    from pywinauto import Desktop

    user32 = ctypes.windll.user32
    pids = {proc.info["pid"] for proc in psutil.process_iter(["pid", "name"])
            if (proc.info.get("name") or "").lower() == "cloudmusic.exe"}
    handles = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _lparam):
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value in pids and user32.IsWindowVisible(hwnd):
            handles.append(hwnd)
        return True

    user32.EnumWindows(callback, 0)
    desktop = Desktop(backend="uia")
    for hwnd in handles:
        try:
            window = desktop.window(handle=hwnd)
            if window.child_window(auto_id="btn_pc_minibar_play").exists(timeout=0.4):
                return window
        except Exception:
            continue
    raise RuntimeError("没找到带播放按钮的网易云窗口")


def _button(window, auto_id):
    return window.child_window(auto_id=auto_id)


def state() -> dict:
    try:
        window = _window()
        button = _button(window, "btn_pc_minibar_play")
        if not button.exists(timeout=1):
            return {"ok": False}
        name = (button.window_text() or "").strip().lower()
        return {"ok": True, "playing": name != "play", "title": window.window_text()}
    except Exception as error:
        return {"ok": False, "error": str(error)[:120]}


def press(auto_id: str) -> dict:
    try:
        window = _window()
        button = _button(window, auto_id)
        if not button.exists(timeout=1):
            return {"ok": False, "error": "找不到按钮"}
        try:
            button.invoke()
        except Exception:
            button.click_input()
        return {"ok": True}
    except Exception as error:
        return {"ok": False, "error": str(error)[:120]}


if __name__ == "__main__":
    action = sys.argv[1] if len(sys.argv) > 1 else "state"
    if action == "state":
        result = state()
    elif action == "playpause":
        result = press("btn_pc_minibar_play")
    elif action == "next":
        result = press("btn_pc_minibar_next")
    elif action == "prev":
        result = press("btn_pc_minibar_prev")
    else:
        result = {"ok": False, "error": "未知动作"}
    print(json.dumps(result, ensure_ascii=False))
