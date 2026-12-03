"""统一的语音合成启动方式：在 Windows Terminal 里开一个带标题、带日志的标签。

不要再走 start_api.bat —— 它把输出重定向到文件，窗口里只剩「请按任意键继续」，
用户看不到任何日志，也认不出是哪个服务。
"""

from __future__ import annotations

import os
import subprocess

TITLE = "语音合成9880"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _gpt_dir() -> str:
    """语音合成目录：从「设置 → 依赖路径」读，没设置就是空串（不再猜 C:\\GPT-SoVITS）。"""
    from lib import paths

    return paths.get("tts_dir")


def _port_open(port: int = 9880) -> bool:
    from lib import net

    return net.port_open(port, timeout=0.6)


def _launch(argv: list, workdir: str) -> bool:
    """启动 TTS。

    源码版用 WT 标签；打包版是 GUI 进程（wt 标签静默失效），改成输出落
    `data/services/语音合成9880.log` + 不显示窗口——开新控制台窗口时它会在
    还没监听端口前就消失，什么报错都留不下（实测）。
    """
    try:
        from lib import apppaths

        packaged = apppaths.packaged()
        child_env = apppaths.child_env()
    except Exception:  # noqa: BLE001 - 判断不出来就按源码版走
        packaged = False
        child_env = None
    try:
        from lib import service_window

        if not service_window.show_windows():
            try:
                service_window.launch_hidden(TITLE, argv, workdir, child_env)
                return True
            except OSError as error:
                print(f"[语音合成] 隐藏启动失败：{error}")
                return False
    except Exception:  # noqa: BLE001 - 开关读不到就按开窗口处理
        pass
    new_console = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    if packaged:
        # 2026-11-07 用户要求：所有服务用同一个终端窗口开标签，别各开各的。
        # 先试 wt（实测能开），没有 wt 的老系统才退回 PowerShell 窗口。
        command = subprocess.list2cmdline([str(item) for item in argv])
        inner = f"title {TITLE} && cd /d {workdir} && {command} & exit /b 0"
        try:
            subprocess.Popen(["wt.exe", "-w", "0", "new-tab", "--title", TITLE,
                              "cmd", "/c", inner], creationflags=NO_WINDOW, env=child_env)
            try:
                from lib import apppaths

                apppaths.activate_terminal()
            except Exception:  # noqa: BLE001, S110 - 拉前台失败不影响启动
                pass
            return True
        except OSError:
            pass   # 没有 wt 就退回下面的 PowerShell 窗口
        shell = ["powershell", "-NoLogo", "-NoProfile", "-NoExit", "-Command",
                 "$host.UI.RawUI.WindowTitle='语音合成9880'; & " + command]
        info = subprocess.STARTUPINFO()
        info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        info.wShowWindow = getattr(subprocess, "SW_SHOWMINIMIZED", 2)
        try:
            subprocess.Popen(shell, cwd=workdir, env=child_env,
                             creationflags=new_console, startupinfo=info)
            return True
        except OSError:
            return False
    command = subprocess.list2cmdline([str(item) for item in argv])
    try:
        subprocess.Popen(["wt.exe", "-w", "-1", "new-tab", "--title", TITLE, "cmd", "/k", command],
                         creationflags=NO_WINDOW)
        return True
    except OSError:
        try:
            subprocess.Popen(list(argv), cwd=workdir, creationflags=new_console)
            return True
        except OSError:
            return False


def launch_tts_console() -> bool:
    """开一个「语音合成9880」终端窗口，日志直接打在窗口里。返回是否发出启动。

    9880 已经在监听就直接返回：以前控制台开关、翻唱预处理、守护三条路各调一次，
    会开出好几个 api_v2，抢不到端口的那几个还赖在标签里。
    """
    gpt_dir = _gpt_dir()
    if not gpt_dir:
        return False
    gpt_py = os.path.join(gpt_dir, "env", "python.exe")
    if not os.path.isfile(gpt_py):
        return False
    if _port_open():
        return True
    return _launch([gpt_py, "api_v2.py"], gpt_dir)
