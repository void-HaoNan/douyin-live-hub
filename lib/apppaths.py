"""程序路径：源码版和打包版（PyInstaller）各自去哪读、去哪写。

三种目录，别混用：

- ``app_dir()``：程序所在的**可写**目录。源码版=项目根，打包版=exe 所在目录。
  ``data/``、日志、设置都落在这里——打包版绝不能写进 ``_internal/``，
  否则用户升级覆盖时会把登录态和用量一起带走。
- ``res_dir()``：**只读**资源目录（``assets/``、``VERSION``）。源码版=项目根，
  打包版=PyInstaller 的解包目录（``sys._MEIPASS``）。
- ``services_dir()``：服务脚本目录。源码版=项目根，打包版=exe 目录下的 ``services/``。

还有一个容易错的地方：``sys.executable`` 在打包版里是**控制台 exe 自己**，不是解释器。
服务要用本机 Python 跑，所以 ``python_exe()`` 在打包版会去设置里找、再找 PATH。

打包版和源码版的行为差别只集中在这个文件里，别在别处写 ``getattr(sys, "frozen")``。
"""
from __future__ import annotations

import glob
import os
import sys

# 本文件在 <root>/lib/apppaths.py，往上两级就是项目根
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def frozen() -> bool:
    """是不是 PyInstaller 打出来的可执行程序。"""
    return bool(getattr(sys, "frozen", False))


def runtime_dir() -> str:
    """自带 Python 运行时目录（绿色版）；源码版没有就是空串。

    绿色版布局（见 docs/打包方案-2026-11-06-重做.md）：

        <包根>\\runtime\\python.exe
        <包根>\\Lib …（不，site-packages 在 runtime\\Lib 下）
        <包根>\\控制台.py、hub.py …（业务代码照旧摊平在包根）

    只认「包根下既有 runtime\\python.exe」这一条判据，其它都不要猜。
    """
    candidate = os.path.join(ROOT, "runtime")
    if os.path.isfile(os.path.join(candidate, "python.exe")):
        return candidate
    return ""


def packaged() -> bool:
    """现在这套东西是不是「打包版」——包括由它拉起的服务脚本。

    三种打包形态都算：
    - PyInstaller 出来的 exe（sys.frozen）
    - 旧的薄壳包（exe 旁边有 _internal/）
    - 绿色版（包根有 runtime/，脚本由自带的 python.exe 执行）
    共同点：没有终端会话，`wt.exe new-tab` 开标签会静默失败。
    """
    if frozen():
        return True
    if runtime_dir():
        return True
    return os.path.isdir(os.path.join(ROOT, "_internal"))


def app_dir() -> str:
    """可写目录：源码版是项目根，打包版是 exe 所在目录。"""
    if frozen():
        return os.path.dirname(os.path.abspath(sys.executable))
    return ROOT


def res_dir() -> str:
    """只读资源目录（assets / VERSION）。

    打包版优先用 exe 旁边的 ``assets/``（服务进程也要读同一份，打两份白占 28MB）；
    exe 目录里没有 assets 才退回 PyInstaller 的解包目录。
    """
    if frozen():
        beside = app_dir()
        if os.path.isdir(os.path.join(beside, "assets")):
            return beside
        return getattr(sys, "_MEIPASS", None) or beside
    return ROOT


def services_dir() -> str:
    """服务脚本目录：和程序同一个目录。

    打包版**故意不把服务放进 services/ 子目录**：服务脚本里到处都是
    `HERE = dirname(__file__)`，放进子目录后 data/、models/、assets/ 全部跟着
    变成 services/data、services/models，和控制台读的包根 data/ 变成两份
    （改设置不同步、麦克风模型找不到）。摊平之后打包版和源码版路径语义完全一致。
    """
    return app_dir()


PY_ENV_DROP = ("PYTHONPATH", "PYTHONHOME", "PYTHONSTARTUP", "PYTHONUSERBASE",
               "PYTHONEXECUTABLE", "_MEIPASS2")


def child_env(extra: dict | None = None) -> dict:
    """外部服务进程该用的环境变量。

    两件事（都是实测踩出来的）：
    - 临时目录指到 `<包根>/data/tmp`：GPT-SoVITS 起来时报
      「No usable temporary directory found in [...]」，是启动器把 TMP/TEMP 传坏了；
    - 清掉 PYTHONPATH / PYTHONHOME 之类：GPT-SoVITS 是 Python 3.10、AstrBot 是 uv 装的，
      继承过去的路径会让它们加载到错的库。
    """
    merged = dict(extra if extra is not None else os.environ)
    for name in PY_ENV_DROP:
        merged.pop(name, None)
    temp = os.path.join(app_dir(), "data", "tmp")
    try:
        os.makedirs(temp, exist_ok=True)
        merged["TMP"] = temp
        merged["TEMP"] = temp
        merged["TMPDIR"] = temp
    except OSError:
        pass
    return merged


def activate_terminal(delay: float = 0.8) -> None:
    """把 Windows Terminal 窗口还原到前台：启动服务后日志窗口要出现在任务栏。

    2026-11-07 用户要求：启动服务 / 恢复服务都必须看得见日志窗口。
    wt 用 -w 0 并进已有窗口时可能还是最小化的，这里主动还原并前置。
    """
    import threading
    import time

    def work() -> None:
        time.sleep(delay)
        try:
            import ctypes
            from ctypes import wintypes

            import psutil

            user32 = ctypes.windll.user32
            pids = {
                proc.info["pid"]
                for proc in psutil.process_iter(["pid", "name"])
                if (proc.info.get("name") or "").lower() == "windowsterminal.exe"
            }
            if not pids:
                return
            found: list = []

            def _cb(hwnd, _lp):
                pid = wintypes.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                if pid.value in pids and user32.IsWindowVisible(hwnd):
                    found.append(hwnd)
                return True

            callback = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(_cb)
            user32.EnumWindows(callback, 0)
            for hwnd in found:
                user32.ShowWindow(hwnd, 9)      # SW_RESTORE：最小化的窗口还原出来
                user32.SetForegroundWindow(hwnd)
        except Exception:  # noqa: BLE001 - 拉前台失败不影响服务启动
            return

    threading.Thread(target=work, daemon=True).start()


def python_exe() -> str:
    """服务用哪个解释器。

    绿色版：包内自带的 ``runtime\\python.exe``，不碰系统 Python；
    源码版：当前解释器（pythonw 换成 python）；
    旧薄壳包：exe 自己不是解释器，先读设置 ``path.python``，再找 PATH。
    """
    bundled = runtime_dir()
    if bundled:
        return os.path.join(bundled, "python.exe")
    if not frozen():
        exe = sys.executable or "python"
        if exe.lower().endswith("pythonw.exe"):
            return exe[: -len("pythonw.exe")] + "python.exe"
        return exe
    configured = ""
    try:
        from lib import settings

        configured = str(settings.get("path.python") or "").strip()
    except Exception:  # noqa: BLE001 - 设置坏了也得能启动，退回 PATH
        configured = ""
    if configured and _usable_python(configured):
        return configured
    found = _scan_python()
    if found:
        return found
    return "python"


def _usable_python(path: str) -> bool:
    """这个 exe 能不能当真解释器用。

    微软商店的 ``WindowsApps\\python.exe`` 是个占位别名：跑它只会弹商店，
    而它往往排在 PATH 最前面。踩过这个坑：打包版「启动服务」点了没反应。
    """
    if not path or not os.path.isfile(path):
        return False
    lowered = os.path.abspath(path).lower()
    return "\\windowsapps\\" not in lowered


def _scan_python() -> str:
    """按「PATH → 用户目录里的 Python 安装」找真解释器，跳过商店占位。"""
    names = ("python.exe", "pythonw.exe")
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        folder = folder.strip().strip('"')
        if not folder:
            continue
        for name in names:
            candidate = os.path.join(folder, name)
            if _usable_python(candidate):
                return candidate
    local = os.environ.get("LOCALAPPDATA", "")
    if local:
        pattern = os.path.join(local, "Programs", "Python", "Python3*", "python.exe")
        for candidate in sorted(glob.glob(pattern), reverse=True):
            if _usable_python(candidate):
                return candidate
    for candidate in sorted(glob.glob(r"C:\Python3*\python.exe"), reverse=True):
        if _usable_python(candidate):
            return candidate
    return ""


def _terminal_window_handles(title_part: str) -> list:
    """找标题里带 title_part 的终端窗口句柄。"""
    try:
        import ctypes
        from ctypes import wintypes

        user32 = ctypes.windll.user32
        found: list = []

        def _cb(hwnd, _lp):
            length = user32.GetWindowTextLengthW(hwnd)
            if length:
                buf = ctypes.create_unicode_buffer(length + 1)
                user32.GetWindowTextW(hwnd, buf, length + 1)
                # 忽略空格再比：进程自己 SetConsoleTitleW 时可能写成「本地嵌入 8899」，
                # 而启动参数写的是「本地嵌入8899」，带不带空格都要能对上
                window_title = buf.value.replace(" ", "").replace("\u3000", "")
                want = (title_part or "").replace(" ", "").replace("\u3000", "")
                if want and want in window_title and user32.IsWindowVisible(hwnd):
                    found.append(hwnd)
            return True

        callback = ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)(_cb)
        user32.EnumWindows(callback, 0)
        return found
    except Exception:  # noqa: BLE001 - 枚举失败就当没找到
        return []


def minimize_window(title_part: str, delay: float = 1.2) -> None:
    """启动服务后把它的终端窗口最小化（不挡视线）。

    新窗口是异步创建的，所以要等一会儿再找；找不到就算了，不影响服务。
    """
    import threading
    import time

    def work() -> None:
        time.sleep(delay)
        try:
            import ctypes

            user32 = ctypes.windll.user32
            for hwnd in _terminal_window_handles(title_part):
                user32.ShowWindow(hwnd, 6)  # SW_MINIMIZE
        except Exception:  # noqa: BLE001, S110 - 最小化失败不影响服务
            pass

    threading.Thread(target=work, daemon=True).start()


def pythonw_exe() -> str:
    """不带控制台的解释器；找不到就退回 python。"""
    bundled = runtime_dir()
    if bundled:
        candidate = os.path.join(bundled, "pythonw.exe")
        if os.path.isfile(candidate):
            return candidate
        return os.path.join(bundled, "python.exe")
    exe = python_exe()
    if os.path.basename(exe).lower() == "python.exe":
        candidate = os.path.join(os.path.dirname(exe), "pythonw.exe")
        if os.path.isfile(candidate):
            return candidate
    return exe
