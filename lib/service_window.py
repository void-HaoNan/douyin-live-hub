"""服务窗口开关：拉起子服务时，是开终端窗口，还是完全隐藏。

设置项 `start.show_windows`：
- True（默认，保持原有行为）：照旧用 Windows Terminal 开标签 / 独立最小化窗口，
  日志打在窗口里，方便开发调试；
- False：一个窗口都不弹，子进程输出重定向到 `data\\services\\<服务名>.log`，
  出问题去那个日志里翻。

调用方：`console_helpers._launch_window`（控制台启动服务）、
`watchdog._start_tab`（守护自愈）、`tts_launch._launch`（语音合成）。
"""
from __future__ import annotations

import os
import subprocess

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def show_windows() -> bool:
    """设置里「服务窗口」开着吗；读不到就按开处理（保持旧行为）。"""
    try:
        from lib import settings

        return bool(settings.get("start.show_windows"))
    except Exception:  # noqa: BLE001 - 设置模块坏了也不能拦住启动服务
        return True


def log_path(title: str) -> str:
    """隐藏启动时子进程的输出文件：`<包目录>\\data\\services\\<服务名>.log`。"""
    try:
        from lib import apppaths

        base = os.path.join(apppaths.app_dir(), "data", "services")
    except Exception:  # noqa: BLE001 - 取不到包目录就退回当前目录
        base = os.path.join(os.getcwd(), "data", "services")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        base = os.getcwd()
    safe = "".join(ch for ch in str(title) if ch not in '\\/:*?"<>|').strip() or "service"
    return os.path.join(base, safe + ".log")


def launch_hidden(title: str, argv: list, cwd: str | None = None,
                  env: dict | None = None) -> subprocess.Popen:
    """不显示窗口地拉起一个服务，输出写日志文件。

    异常往上抛：调用方要按「启动失败」记一笔，而不是假装起好了。
    """
    path = log_path(title)
    try:
        handle = open(path, "ab", buffering=0)  # noqa: SIM115 - 句柄只交给 Popen，随后关闭
    except OSError:
        handle = None
    try:
        return subprocess.Popen(
            [str(item) for item in argv], cwd=cwd, env=env,
            stdin=subprocess.DEVNULL,
            stdout=handle, stderr=subprocess.STDOUT if handle else None,
            creationflags=NO_WINDOW)
    finally:
        if handle is not None:
            handle.close()
