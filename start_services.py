"""开机/一键启动：在同一个 Windows Terminal 窗口里，用标签把直播服务全套拉起来。

只开一个窗口，一个服务一个标签；已经在跑就直接退出，不重复开。
用 pythonw 跑这个脚本也不会产生空白窗口——它自己不占终端，服务都在标签里。
"""

from __future__ import annotations

import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(HERE, "data")


def _tab_env(title: str) -> dict:
    """插件类服务要指定数据目录：AstrBot 里的抖音插件读 data/settings.json，
    不指定就退回源码目录那份旧设置，面板关了开关它照样回（2026-11-08 实测假开关）。"""
    env = os.environ.copy()
    if str(title).startswith("AstrBot"):
        env["PYMSS_DATA_DIR"] = DATA_DIR
    return env


def _pick_python() -> str:
    """当前解释器优先；打包或换机器后仍能找到 python。"""
    if sys.executable and os.path.isfile(sys.executable):
        return sys.executable
    import shutil

    for name in ("python.exe", "pythonw.exe"):
        found = shutil.which(name)
        if found:
            return found
    return "python"


def _path_setting(key: str) -> str:
    """外部程序的安装路径统一走 lib/paths；没设置就是空串（本机没装）。"""
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from lib import paths

        return paths.get(key.removeprefix("path."))
    except Exception:  # noqa: BLE001 - 设置读不到按没设置处理
        return ""


def _astrbot_exe() -> str:
    """AstrBot 主程序：设置里的优先；没设置就按 uv 的默认位置猜。"""
    return _path_setting("path.astrbot_exe") or os.path.join(
        os.path.expanduser("~"), ".local", "bin", "astrbot.exe")


def _astrbot_root() -> str:
    """AstrBot 根目录：cwd 下必须有 `.astrbot`，实际就是用户主目录。"""
    configured = _path_setting("path.astrbot_root")
    if configured and os.path.isdir(configured):
        return configured
    home = os.path.expanduser("~")
    if os.path.exists(os.path.join(home, ".astrbot")):
        return home
    return os.path.dirname(_astrbot_exe())


PY = _pick_python()
HERE = os.path.dirname(os.path.abspath(__file__))
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# (标题, 工作目录, 命令参数, 端口, 进程标记)
# 端口 > 0 时先看端口；进程标记用来判断没有端口的服务（守护）。
# 不查就直接开标签会多开一份：2026-11-03 网易云就同时挂了两个 node，旧的占着 3003，新的绑不上还赖着不走。
TABS: list[tuple] = []
#: 路径没设置、这次不拉起的服务（main 里打一行说明，别让人以为漏了）
SKIPPED: list[str] = []


def _add(title: str, cwd: str, argv: list, port: int, marker: str, needs: str = "") -> None:
    """登记一个服务；需要路径但没设置的就跳过并记下原因。"""
    if needs and not _path_setting(needs):
        SKIPPED.append(f"{title}（未设置 {needs}）")
        return
    TABS.append((title, cwd, argv, port, marker))


def _build_tabs() -> None:
    # 中台由守护循环拉起（单实例、带退避），别直接起 hub.py，否则会和 supervisor 各开一个
    _add("中台8897", HERE, ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                           "-File", os.path.join(HERE, "hub_supervisor.ps1")], 8897, "hub_supervisor.ps1")
    _add("嵌入8899", HERE, [PY, "-X", "utf8", "embed_server.py"], 8899, "embed_server.py")
    _add("守护", HERE, [PY, "-X", "utf8", "watchdog.py"], 0, "watchdog.py")
    tts_dir = _path_setting("path.tts_dir")
    _add("语音9880", tts_dir,
         [os.path.join(tts_dir, "env", "python.exe"), "api_v2.py"], 9880, "api_v2.py",
         needs="path.tts_dir")
    # 必须走 start.ps1 -Port 3003：直接跑 repo/app.js 会绑到默认 3000，
    # 端口探不到 3003 就判定失败，中台取歌全挂（2026-11-08 实测计时时踩到）
    netease_dir = _path_setting("path.netease_dir")
    _add("网易云3003", netease_dir,
         ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
          "-File", os.path.join(netease_dir, "start.ps1"), "-Port", "3003"], 3003, "netease-api",
         needs="path.netease_dir")
    # 翻唱中间层 3333 交给 AstrBot 插件（auto_middleware）：开机不再单独开，
    # 否则会和插件抢端口，插件关了也留进程。手动调试用控制台面板的「翻唱中间层」行。
    rvc_dir = _path_setting("path.rvc_dir")
    _add("RVC7897", rvc_dir,
         [os.path.join(rvc_dir, "go-webui.bat")], 7897, "webui.py", needs="path.rvc_dir")
    _add("AstrBot6186", _astrbot_root(), [_astrbot_exe(), "run"], 6186, "astrbot")
    snowluma = _path_setting("path.snowluma_dir")
    _add("SnowLuma5099", snowluma,
         [os.path.join(snowluma, "node.exe"), "index.mjs"], 5099, "index.mjs",
         needs="path.snowluma_dir")


_build_tabs()


def _rvc_on() -> bool:
    """RVC 变声开关（设置项 voice.rvc_enabled）；读不到按开处理。"""
    try:
        if os.path.dirname(os.path.abspath(__file__)) not in sys.path:
            sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        from lib import settings

        return bool(settings.rvc_enabled())
    except Exception:  # noqa: BLE001 - 读不到按开
        return True


if not _rvc_on():
    TABS = [tab for tab in TABS if tab[0] != "RVC7897"]


def port_open(port: int) -> bool:
    from lib import net

    return net.port_open(port)


def process_running(marker: str) -> bool:
    if not marker:
        return False
    try:
        import psutil
    except Exception:
        return False
    for proc in psutil.process_iter(["name", "cmdline"]):
        name = (proc.info.get("name") or "").lower()
        # 只看真正的解释器进程：wt/cmd/powershell 的命令行里也带着整串启动参数，
        # 会把「正在跑」误判成真（2026-11-03 守护就是这么被跳过的）
        if name not in ("python.exe", "pythonw.exe"):
            continue
        cmd = " ".join(proc.info.get("cmdline") or [])
        if marker in cmd and "psutil" not in cmd:
            return True
    return False


def _tab_present(tab) -> bool:
    port, marker = tab[3], tab[4]
    return bool((port and port_open(port)) or process_running(marker))


def _still_missing(tabs) -> list:
    """端口没开且启动进程也不在的，才需要后台直起。"""
    return [tab for tab in tabs if not _tab_present(tab)]


def spawn_direct(tabs) -> int:
    """兜底：不开终端窗口，直接把服务当后台进程起。

    为什么需要：wt.exe 在「没有交互式终端会话」的上下文里会秒退（开机后由计划任务/控制台拉起时常见），
    Popen 本身不报错，于是脚本以为开好了，实际一个服务都没起——重启电脑后只剩中台就是这原因。
    """
    started = 0
    for title, cwd, command, port, marker in tabs:
        try:
            subprocess.Popen(["cmd", "/c"] + list(command), cwd=cwd,
                             env=_tab_env(title), creationflags=NO_WINDOW)
            started += 1
            print(f"  后台直起：{title}")
        except Exception as error:  # noqa: BLE001 - 一个起不来不影响其它
            print(f"  后台直起失败 {title}：{error}")
    return started


def main() -> int:
    # 不再因为「中台在跑」就整体退出：中台在、别的服务掉了一样要补起来。
    # 每个标签自己看端口/进程，已经在跑的跳过。
    if SKIPPED:
        print("路径没设置、这次不拉：" + "、".join(SKIPPED))
    pending = []
    skipped = []
    for tab in TABS:
        title = tab[0]
        if _tab_present(tab):
            skipped.append(title)
            continue
        pending.append(tab)
    if not pending:
        print("所有服务都在跑，不用再开窗口。")
        return 0
    if skipped:
        print("已经在跑、跳过：" + "、".join(skipped))
    from lib import service_priority

    def launch(tabs, window: str) -> bool:
        """在同一个终端窗口里按标签拉起一批服务。window=-1 新开窗口，0 追加。"""
        if not tabs:
            return True
        args: list[str] = ["-w", window]
        for index, tab in enumerate(tabs):
            title, cwd, command = tab[0], tab[1], tab[2]
            if index:
                args.append(";")
            args += ["new-tab", "--title", title, "cmd", "/c",
                     f"title {title} && cd /d {cwd} && "
                     + (f'set PYMSS_DATA_DIR={DATA_DIR} && ' if str(title).startswith("AstrBot") else "")
                     + " ".join(command) + " & exit /b 0"]
        try:
            subprocess.Popen(["wt.exe"] + args, creationflags=NO_WINDOW)
            return True
        except Exception as error:  # noqa: BLE001 - 一个窗口开不出来不影响其它批
            print(f"启动失败（{window}）：{error}")
            return False

    def launch_or_direct(tabs, window: str, wait: float = 8.0) -> None:
        """先试终端标签；等一会儿还没起来就改后台直起（wt 在无交互会话里会秒退）。"""
        if not tabs:
            return
        launch(tabs, window)
        time.sleep(wait)
        missing = _still_missing(tabs)
        if missing:
            print("终端窗口没拉起，改用后台直起：" + "、".join(tab[0] for tab in missing))
            spawn_direct(missing)

    # 第一批：播放链路 + 数据入口（中台/网易云/嵌入/守护），先让点歌能出声
    fast, slow = service_priority.split(pending)
    slow_rest = slow

    launch_or_direct(fast, "-1")
    if fast:
        print("第一批已开：" + "、".join(tab[0] for tab in fast))

    def wait_ready(timeout: float) -> bool:
        """等播放链路就绪（中台 + 网易云端口）。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            if service_priority.ready(port_open):
                return True
            time.sleep(2)
        return False

    if wait_ready(90):
        print("播放链路已就绪，开始起慢服务。")
    else:
        print("播放链路 90 秒没就绪，慢服务照常起（不挡播放）。")

    launch_or_direct(slow_rest, "0")
    if slow_rest:
        print("第二批已开：" + "、".join(tab[0] for tab in slow_rest))

    # 翻唱中间层（3333）由 AstrBot 插件随机器人一起拉起，这里不再等 RVC 并单独开。
    return 0


if __name__ == "__main__":
    sys.exit(main())
