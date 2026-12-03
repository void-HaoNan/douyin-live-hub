"""守护：所有直播服务掉线自动拉起，每 20 秒检查一次。

中台特殊：启动前先看外面那层守护循环（hub_supervisor.ps1）在不在——在就只杀中台本体交给它拉起，
不再新开窗口；不在才开新标签。连续两轮失败才动手，避免一次抖动误杀。

用法：python watchdog.py            前台常驻
     python watchdog.py --once     只检查一次，返回码 0 正常
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
# 一律用 python.exe 起服务：pythonw 没有控制台，窗口里什么都看不到
PYTHON = sys.executable[:-len("pythonw.exe")] + "python.exe" if sys.executable.lower().endswith("pythonw.exe") else sys.executable
PYTHONW = os.path.join(os.path.dirname(PYTHON), "pythonw.exe")
HUB = os.path.join(HERE, "hub.py")
HEALTH = "http://127.0.0.1:8897/health"
HUB_URL = "http://127.0.0.1:8897"
LOG_DIR = os.path.join(HERE, "data")
LOG_FILE = os.path.join(LOG_DIR, "watchdog.log")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

# 服务清单：端口 / 进程标记 / 启动方式 / HTTP 探活地址
# 外部程序路径一律从 lib/paths 读设置（换台电脑不许猜盘符）：
# 没设置的那一项，守护既不拉起也不报「掉线」，交给面板显示「未设置」。


def _path_setting(key: str) -> str:
    """读路径设置——统一走 lib/paths；没设置就是空串。"""
    try:
        if HERE not in sys.path:
            sys.path.insert(0, HERE)
        from lib import paths

        return paths.get(key.removeprefix("path."))
    except Exception:  # noqa: BLE001 - 设置读不到按没设置处理
        return ""


def missing_path(item: dict) -> str:
    """这个服务缺哪项路径设置（空串=齐了）；缺了就跳过，别拿空路径起进程。"""
    key = str(item.get("needs") or "")
    if not key:
        return ""
    return "" if _path_setting(key) else key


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


def _start_tts():
    """语音合成：和别的服务一样用终端标签窗口（tts_launch 的打包分支会退回 PowerShell 窗口）。"""
    tts_dir = _path_setting("path.tts_dir")
    if not tts_dir:
        log("语音合成目录没设置（path.tts_dir），跳过")
        return None
    python = os.path.join(tts_dir, "env", "python.exe")
    return _start_tab("语音合成9880", tts_dir, [python, "api_v2.py"])


def _start_netease():
    netease_dir = _path_setting("path.netease_dir")
    if not netease_dir:
        log("网易云接口目录没设置（path.netease_dir），跳过")
        return None
    return _start_tab(
        "网易云3003", os.path.join(netease_dir, "repo"),
        [os.path.join(netease_dir, "node-v22.14.0-win-x64", "node.exe"), "app.js"],
        env={**os.environ, "PORT": "3003",
             "NO_PROXY": "127.0.0.1,localhost,::1", "no_proxy": "127.0.0.1,localhost,::1"})


def _start_rvc():
    rvc_dir = _path_setting("path.rvc_dir")
    if not rvc_dir:
        log("RVC 目录没设置（path.rvc_dir），跳过")
        return None
    return _start_tab("RVC7897", rvc_dir,
                      [os.path.join(rvc_dir, "runtime", "python.exe"),
                       "webui.py", "--port", "7897", "--noautoopen"])


def _start_snowluma():
    snowluma = _path_setting("path.snowluma_dir")
    if not snowluma:
        log("SnowLuma 目录没设置（path.snowluma_dir），跳过")
        return None
    return _start_tab("SnowLuma5099", snowluma,
                      [os.path.join(snowluma, "node.exe"), "index.mjs"],
                      env={**os.environ, "SNOWLUMA_ACCEPT_EULA": "1",
                           "SNOWLUMA_ACCEPT_PRIVACY": "1"})


def _minimized_console():
    """开一个独立控制台窗口，启动后最小化：日志在窗口里能看到，又不挡桌面。

    用户要求（2026-11-07）：打包版必须保留每个服务的黑窗口，
    旧版就是「窗口一闪就没、什么都不留下」，排错时什么都看不到。
    """
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = getattr(subprocess, "SW_SHOWMINIMIZED", 2)
    return subprocess.CREATE_NEW_CONSOLE, info


def _start(args, cwd=None, env=None, console=False):
    if console:
        flags, info = _minimized_console()
        return subprocess.Popen(args, cwd=cwd, env=env,
                                creationflags=flags, startupinfo=info)
    return subprocess.Popen(args, cwd=cwd, env=env, creationflags=NO_WINDOW)


def _missing_needs(item: dict) -> str:
    """守护侧也判一次：路径没设置就别拉，免得每轮都失败。

    2026-11-12：控制台那边已经跳过未安装的，守护如果照拉，会一直重试
    同一个起不来的服务（日志刷屏、还占着启动队列）。
    """
    try:
        from console_helpers import missing_path

        return missing_path(item)
    except Exception:  # noqa: BLE001 - 判不了就当没缺，交回原逻辑
        return ""


def _start_tab(title: str, workdir: str, argv: list, env: dict | None = None):
    """跟 start_services 一模一样的窗口方式：Windows Terminal 里加一个标签页。

    2026-11-07 用户要求：照旧项目来——一个终端窗口、每个服务一个标签。
    `-w 0` 是「并进最近那个终端窗口」（没有就新建），所以服务重启不会每次
    多一个任务栏窗口；标签里用 cmd /c 跑，日志直接打在标签里。
    """
    try:
        from lib import apppaths

        env = apppaths.child_env(env)
    except Exception:  # noqa: BLE001, S110 - 用不了就按原环境启动
        pass
    try:
        from lib import service_window

        if not service_window.show_windows():
            return service_window.launch_hidden(title, argv, workdir, env)
    except Exception as error:  # noqa: BLE001 - 开关坏了按原来的开窗口走
        log(f"读服务窗口开关失败，按开窗口处理：{error}")
    command = subprocess.list2cmdline([str(item) for item in argv])
    inner = f"title {title} && cd /d {workdir} && {command} & exit /b 0"
    try:
        proc = subprocess.Popen(["wt.exe", "-w", "-1", "new-tab", "--title", title,
                                 "cmd", "/c", inner], creationflags=NO_WINDOW, env=env)
        try:
            from lib import apppaths

            # 用户要求：服务窗口单独开，开完立刻最小化
            apppaths.minimize_window(title)
        except Exception:  # noqa: BLE001 - 最小化失败不影响启动
            pass
        return proc
    except OSError:
        # 没有 wt（老系统）才退回最小化控制台
        flags, info = _minimized_console()
        return subprocess.Popen([str(item) for item in argv], cwd=workdir, env=env,
                                creationflags=flags, startupinfo=info)


PET_MARKER = "run_module('pet'"


def pet_dir() -> str:
    """桌宠目录：设置里「桌宠目录」填的那份；没填就是空串（不猜本机路径）。"""
    return _path_setting("path.pet_dir")


def pet_command() -> list:
    """桌宠的启动命令。

    为什么不用 `-m pet`：绿色版运行时是 embedding 版（目录里有 python312._pth），
    它**不会**把当前工作目录放进 sys.path，`-m` 找不到包外目录里的 pet 包。
    这里显式插路径再 runpy 跑，源码版和打包版同一条命令，行为一致。
    """
    folder = pet_dir()
    code = ("import sys, runpy; sys.path.insert(0, %r); "
            "runpy.run_module('pet', run_name='__main__', alter_sys=True)" % folder)
    return [PYTHONW, "-X", "utf8", "-c", code]


def clear_stale_pet_lock() -> None:
    """清掉桌宠异常退出留下的实例锁。

    桌宠用 %APPDATA%\\dsh-pet-standalone\\overlay-instance.lock 做单实例门，
    进程被强杀时锁会留下，下次启动直接被挡（「已有实例持有进程门，拒绝启动」）。
    锁第一行是持有者 pid：pid 已经不在就删，判不准就留着——宁可让桌宠自己报错，
    也不能把活着的实例锁删了，那样会跑出两个桌宠。
    """
    appdata = os.environ.get("APPDATA") or os.path.expanduser("~")
    folder = os.path.join(appdata, "dsh-pet-standalone")
    for name in ("overlay-instance.lock", ".config-write.lock"):
        path = os.path.join(folder, name)
        if not os.path.isfile(path):
            continue
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                pid = int(handle.readline().strip())
        except (OSError, ValueError):
            continue
        try:
            import psutil

            alive = psutil.pid_exists(pid)
        except Exception:  # noqa: BLE001 - 查不了就当它还活着，不乱删
            alive = True
        if alive:
            continue
        try:
            os.remove(path)
            log(f"清掉桌宠陈旧锁 {name}（记录里的 pid {pid} 已经不在了）")
        except OSError as error:
            log(f"桌宠陈旧锁删不掉 {name}：{error}")


def start_pet() -> None:
    """拉起桌宠：先清陈旧锁，再用配置里的目录起。

    这里必须留日志：桌宠是 GUI 进程，起没起来界面上看不出来，
    不出声地失败会让人以为「点了重启没反应」。
    """
    clear_stale_pet_lock()
    if not pet_dir():
        log("桌宠目录没设置（path.pet_dir），跳过")
        return
    try:
        # 带 PYMSS_DATA_DIR：桌宠的控制面板靠它找对话记录和服务清单，
        # 不带的话面板读的是老目录，直播间的弹幕和麦克风在面板里都是空的。
        proc = _start(pet_command(), cwd=pet_dir(), env=_hub_env())
        log(f"桌宠已拉起 pid={proc.pid}")
    except Exception as error:  # noqa: BLE001 - 启动失败要留证据，不能静默
        log(f"桌宠启动失败：{type(error).__name__} {error}")


def _hub_data_dir() -> str:
    """中台的 data 目录：外部服务（AstrBot 插件）按这个找对话日志、设置、账本。"""
    try:
        from lib import apppaths

        return os.path.join(apppaths.app_dir(), "data")
    except Exception:  # noqa: BLE001 - 判不出来就用本文件旁边那份
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def _hub_env(extra: dict | None = None) -> dict:
    """带 PYMSS_DATA_DIR 的环境：插件靠它认出「这次的中台数据在哪」。"""
    env = dict(os.environ)
    env["PYMSS_DATA_DIR"] = _hub_data_dir()
    if extra:
        env.update(extra)
    return env


SERVICES = [
    {"name": "直播中台", "port": 8897, "probe": HEALTH, "marker": "hub.py",
     "start": lambda: _start_tab(
       "直播中台8897", HERE,
       ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
        "-File", os.path.join(HERE, "hub_supervisor.ps1")])},
    {"name": "记忆检索", "port": 8899, "marker": "embed_server.py",
     "start": lambda: _start_tab("本地嵌入8899", HERE,
                                 [PYTHON, "-X", "utf8", "embed_server.py"])},
    {"name": "语音合成", "port": 9880, "marker": "api_v2.py", "needs": "path.tts_dir",
     "start": lambda: _start_tts()},
    {"name": "网易云接口", "port": 3003, "marker": "netease-api", "needs": "path.netease_dir",
     "probe": "http://127.0.0.1:3003/search?keywords=x&limit=1",
     # 2026-11-07：不再经 start.ps1（它把 node 隐藏起来、日志重定向到文件），
     # 直接跑 node，日志就打在 PowerShell 窗口里，用户能看见
     "start": lambda: _start_netease()},
    # 翻唱中间层（3333）不在这里管：astrbot_plugin_chorus_cover 0.19.17 起
    # 由插件随 AstrBot 启停（auto_middleware，默认开）。守护再拉一份会和插件互相抢，
    # 关掉 AstrBot 也会被这里重新拉起来，留下进程。2026-11-09 交接给插件。
    # 控制台面板里的「翻唱中间层」行只做状态显示 + 手动重启，手动重启走 start.ps1（不带守护）。
    {"name": "RVC 变声", "port": 7897, "marker": "webui.py", "needs": "path.rvc_dir",
     "start": lambda: _start_rvc()},
    {"name": "AstrBot", "port": 6186, "marker": "astrbot", "marker_strict": True,
     "start": lambda: _start_tab("AstrBot6186", _astrbot_root(),
                                 [_astrbot_exe(), "run"],
                                 env=_hub_env())},
    {"name": "SnowLuma", "port": 5099, "marker": "index.mjs", "needs": "path.snowluma_dir",
     "start": lambda: _start_snowluma()},
    # 桌宠的命令行是 pythonw -c "…runpy.run_module('pet')…"，没有文件参数，
    # 只能继续按子串认（PET_MARKER 就是那段代码里的特征），所以标 marker_loose。
    {"name": "桌宠", "marker": PET_MARKER, "marker_loose": True, "start": start_pet,
     "needs": "path.pet_dir"},
]

# RVC 开关关掉时，守护也不再拉起它（性能差的机器省显卡）
try:
    from lib import settings as _rvc_settings

    if not _rvc_settings.rvc_enabled():
        SERVICES = [item for item in SERVICES if item["name"] != "RVC 变声"]
except Exception:  # noqa: BLE001 - 读不到就保持默认全量
    pass

# ---- 采集监控：B站 / 抖音采集是独立进程，不在 SERVICES 里 ------------------
# 不并进 SERVICES 的原因：hub._service_items() 把 SERVICES 直接吐给 /services，
# 桌宠控制面板在消费它；塞两个 port=0 的采集进去，那边会凭空多出两行。
# 采集的「清单、判活、判卡死、起停」全部在 capture_supervisor.py，这里只调用。


def live_mode() -> str:
    """当前直播源模式：douyin / bilibili / both（与控制台、hub 读的是同一份配置）。

    读不出配置时返回空串：宁可这一轮不盯采集，也不要凭空拉起一个用不到的平台。
    """
    try:
        import config
        cfg = config.load()
        return str(cfg.get("live_mode") or cfg.get("live_source") or "")
    except Exception:
        return ""


def capture_alive(key: str) -> bool:
    """采集进程还活着吗（判断只有一份：capture_supervisor）。"""
    import capture_supervisor

    return capture_supervisor.alive(key)


def capture_hung(key: str) -> bool:
    """进程在、状态文件却很久没更新：连接卡死（判断只有一份：capture_supervisor）。"""
    import capture_supervisor

    return capture_supervisor.hung(key)


def capture_targets() -> list:
    """这一轮要盯的采集项（模式改了就自动跟着变）。"""
    import capture_supervisor

    return [{"name": capture_supervisor.label(key), "capture": key}
            for key in capture_supervisor.CAPTURES if capture_supervisor.want(key)]


def kill_by_marker(marker: str, loose: bool = False) -> int:
    """按命令行特征杀进程：清掉没占端口、卡在加载里的旧实例。

    2026-11-07 交接文档 A3：以前重启只杀「正在监听该端口」的进程，加载中/卡死的
    旧实例没端口，杀不到，一晚上能堆十几个 TTS。
    2026-11-09：判定从子串改成整词比对（见 lib.service_health.marker_match），
    免得把 `_burst_hub.py`、`api_v2.py.bak` 这类文件当成服务本体一起杀掉。
    """
    marker = str(marker or "").strip()
    if not marker:
        return 0
    from lib import service_health

    killed = 0
    try:
        import psutil
    except Exception:  # noqa: BLE001 - 没 psutil 就直接放弃
        return 0
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            argv = proc.info.get("cmdline") or []
            cmd = " ".join(argv)
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
        if not cmd or not service_health.marker_match(argv, marker, loose=loose):
            continue
        if "watchdog" in cmd:
            continue   # 别把守护自己杀了
        try:
            psutil.Process(proc.info["pid"]).kill()
            killed += 1
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            pass
    return killed


def kill_capture(key: str) -> int:
    """杀掉一个采集进程（实现只有一份：capture_supervisor.kill）。"""
    import capture_supervisor

    return 1 if capture_supervisor.kill(key) else 0


def start_capture(key: str):
    """拉起一个采集进程（实现只有一份：capture_supervisor.spawn）。"""
    import capture_supervisor

    return capture_supervisor.spawn(key)


_last_fix = {}
_fix_count = {}
_fail_count = {}   # 连续失败次数

# 启动宽限：端口还没起来但可能正在加载（记忆检索要读 216MB 模型、GPT-SoVITS 要起 torch）。
# 以前固定「两轮没起来就杀」，40 秒内没起来的服务会被反复杀在加载途中，
# 表现就是 watchdog.log 里一直「掉线、自动重启」，服务永远起不来。
WARMUP = {
    "语音合成": 180,   # GPT-SoVITS 冷启动最慢，给足时间
    "记忆检索": 120,   # sherpa/onnx 读模型
    "AstrBot": 120,    # uv 环境 + 插件加载
    "SnowLuma": 90,    # node + 登录
    "桌宠": 90,
}
DEFAULT_WARMUP = 45   # 其它服务：两轮（20s × 2）+ 余量
# 进程还在、端口还没开：说明在加载模型，最多再等这么久才认定卡死
LOADING_LIMIT = 600
_first_down: dict = {}   # 服务名 -> 第一次发现不在线的时间
MAX_FIX_PER_HOUR = 8
COOLDOWN = 90


def log(message: str) -> None:
    line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {message}"
    print(line, flush=True)
    try:
        os.makedirs(LOG_DIR, exist_ok=True)
        with open(LOG_FILE, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def port_alive(port: int) -> bool:
    """端口有没有在监听（实现只有一份：lib.service_health）。"""
    from lib import service_health

    return service_health.port_alive(port)

def http_alive(url: str) -> bool:
    """HTTP 接口通不通（实现只有一份：lib.service_health）。"""
    from lib import service_health

    return service_health.http_alive(url)

def process_alive(marker: str, loose: bool = False) -> bool:
    """命令行里带 marker 的服务进程在不在（实现只有一份：lib.service_health）。

    loose 必须透传：主循环按 item["marker_loose"] 判断桌宠这类没有文件参数的进程。
    2026-11-11 打包测试发现这里少参数，主循环调用直接 TypeError，异常在 restart() 之前
    被吞掉——所有服务掉线都不会被拉起（watchdog.log 里 54 条 TypeError）。
    """
    from lib import service_health

    return service_health.process_alive(marker, loose=loose)

def hub_healthy() -> bool:
    """中台的 /health（实现只有一份：lib.service_health）。"""
    from lib import service_health

    return service_health.hub_healthy()

def supervisor_alive() -> bool:
    """中台外面那层守护循环（hub_supervisor.ps1）在不在。

    2026-11-03：以前守护只看端口，中台一掉就再开一个新窗口跑 supervisor.ps1，
    结果两套守护循环互相抢端口，每 3 秒刷一屏「不重复启动」。现在先看守护循环在不在。
    """
    from lib import service_health

    try:
        import psutil
    except Exception:
        return False
    for proc in psutil.process_iter(["cmdline"]):
        try:
            argv = proc.info.get("cmdline") or []
            cmd = " ".join(argv)
        except Exception:
            continue
        # 2026-11-09：从「含 hub_supervisor.ps1」改成「参数文件名正好是它」，
        # 和认中台本体（runs_script hub.py）同一套判据。
        if service_health.runs_script(argv, "hub_supervisor.ps1") and "psutil" not in cmd:
            return True
    return False


def kill_hub_processes() -> int:
    """只杀中台本体（hub.py），不碰守护循环的 powershell/cmd 壳。

    2026-11-09：判定从「cmdline 含 hub.py」改成「参数里有文件名正好是 hub.py」，
    否则 `_burst_hub.py` 这种压测脚本会被当成中台一起杀掉（实测匹配到过）。
    """
    from lib import service_health

    killed = 0
    try:
        import psutil
    except Exception:
        return 0
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            argv = proc.info.get("cmdline") or []
            cmd = " ".join(argv)
        except Exception:  # noqa: BLE001, S112 - 进程刚退，跳过
            continue
        if not service_health.runs_script(argv, "hub.py"):
            continue
        if "supervisor" in cmd or "psutil" in cmd:
            continue
        try:
            proc.kill()
            killed += 1
        except Exception:  # noqa: BLE001, S112 - 已经退了就算杀过
            pass
    return killed


def kill_supervisors() -> int:
    """连守护循环一起收掉（只在中台进程根本不存在时用）。"""
    from lib import service_health

    killed = 0
    try:
        import psutil
    except Exception:
        return 0
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            argv = proc.info.get("cmdline") or []
            cmd = " ".join(argv)
        except Exception:
            continue
        if service_health.runs_script(argv, "hub_supervisor.ps1") and "psutil" not in cmd:
            try:
                proc.kill()
                killed += 1
            except Exception:
                pass
    return killed


def is_up(item: dict) -> bool:
    """一个服务条目在不在跑（实现只有一份：lib.service_health.is_up）。"""
    # 2026-11-13：采集进程「活着但连接卡死」按掉线处理。
    # 以前只判 alive，进程在就认为正常，结果 events.jsonl 六分钟不增长也没人管，
    # 表现就是「弹幕采集失败、直播间对话列空着」。
    key = item.get("capture")
    if key and capture_alive(key) and capture_hung(key):
        return False
    from lib import service_health

    return service_health.is_up(item)

def restart(item: dict, force: bool = False) -> None:
    """重启一个服务；force=True 是用户在面板上手点的，不受冷却和次数上限限制。"""
    name = item["name"]
    now = time.time()
    needs = missing_path(item)
    if needs:
        # 没设置路径的服务不是「掉线」，是本机没装：既不拉起，也别每分钟报一遍
        stamp_key = name + ":needs"
        if now - _last_fix.get(stamp_key, 0) >= 600:
            _last_fix[stamp_key] = now
            log(f"{name} 没设置「{needs}」，跳过（先去「设置 → 依赖路径」指一下）")
        return
    if not force:
        if now - _last_fix.get(name, 0) < COOLDOWN:
            return
        hour_key = int(now // 3600)
        key = (name, hour_key)
        if _fix_count.get(key, 0) >= MAX_FIX_PER_HOUR:
            log(f"{name} 一小时内重启太多次，暂停自动处理")
            return
        _fix_count[key] = _fix_count.get(key, 0) + 1
    _last_fix[name] = now

    # 中台特殊处理：外面有守护循环时，只杀中台本体让它自己重启，绝不再开一个窗口
    if name == "直播中台":
        if supervisor_alive():
            killed = kill_hub_processes()
            if killed:
                log("中台没响应，杀掉中台进程 %d 个，交给现有守护循环拉起（不新开窗口）" % killed)
                return
            # 守护循环在、中台进程却一个都没有：可能卡在长退避里，收掉重开一份
            gone = kill_supervisors()
            log("守护循环在但没有中台进程，收掉旧守护循环 %d 个，重开一份" % gone)
        item["start"]()
        log("中台掉线，已拉起守护循环")
        return

    # 2026-11-12：没装的依赖不重复拉。控制台已经跳过未安装的，
    # 守护这边如果照拉，会每轮都失败、日志刷屏、还占着启动队列。
    missing = _missing_needs(item)
    if missing:
        log(f"{name} 缺依赖路径（{missing}），跳过不拉；去「设置 → 依赖路径」补上")
        return

    log(f"{name} 掉线，自动重启" if not force else f"{name} 手动重启")
    if item.get("capture"):
        key = item["capture"]
        killed = kill_capture(key)
        if killed:
            import capture_supervisor

            log(f"{capture_supervisor.label(key)} 进程无响应，收掉 {killed} 个，重新拉起")
        try:
            start_capture(key)
        except Exception as error:
            log(f"{name} 重启失败：{error}")
        return
    try:
        if item.get("port") and item.get("name") != "AstrBot":
            try:
                import psutil
                for conn in psutil.net_connections(kind="tcp"):
                    if (conn.laddr and conn.laddr.port == item["port"]
                            and conn.status == psutil.CONN_LISTEN and conn.pid):
                        psutil.Process(conn.pid).kill()
            except Exception:
                pass
        # 没占端口的残留（加载中/卡死的旧实例）按 marker 一起清掉，避免越堆越多
        killed = kill_by_marker(item.get("marker") or "",
                                loose=bool(item.get("marker_loose")))
        if killed:
            log(f"{name} 清掉 {killed} 个旧实例")
        item["start"]()
    except Exception as error:
        log(f"{name} 重启失败：{error}")


RUNTIME_LOG = os.path.join(HERE, "data", "runtime.log")
TTS_ITEM = next((item for item in SERVICES if item["name"] == "语音合成"), None)


_tts_restart_at = 0.0


def tts_recent_failures(minutes: int = 10) -> int:
    """最近 N 分钟、且在上次重启之后的语音合成错误条数。"""
    cutoff = max(time.time() - minutes * 60, _tts_restart_at)
    count = 0
    try:
        with open(RUNTIME_LOG, "r", encoding="utf-8", errors="ignore") as handle:
            for line in handle.readlines()[-1200:]:
                if "流式语音" not in line or "ERROR" not in line:
                    continue
                # 上游/客户端断流不是 9880 坏了：中台已按正常断开处理，
                # 这里再计一次会导致反复重启语音合成（实装 5 次，2026-11-11）
                if "Response payload is not completed" in line or "TransferEncodingError" in line:
                    continue
                try:
                    stamp = time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
                except Exception:
                    continue
                if stamp >= cutoff:
                    count += 1
    except OSError:
        return 0
    return count


def mic_stalled() -> bool:
    """麦克风开着但十分钟没收到任何音频块，说明监听线程死了或设备断了。

    2026-11-07：阈值从 2 分钟提到 10 分钟。主播安静两分钟很正常，以前一超时就
    重启中台，正在放的音乐被打断、再恢复，用户看到的就是「一会儿播放一会儿暂停」。
    """
    try:
        with urllib.request.urlopen(HEALTH, timeout=3) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:
        return False
    if not data.get("mic_on"):
        return False
    age = data.get("mic_age") or 0
    return age > 0 and age > 600


def cleanup_stuck_audio(max_age: int = 45) -> None:
    """清掉卡死的语音 ffplay：适配器重启后这些进程会挂在 pipe 上，偶尔发出杂音。"""
    try:
        import psutil
    except Exception:
        return
    now = time.time()
    for proc in psutil.process_iter(["name", "cmdline", "create_time"]):
        try:
            name = (proc.info.get("name") or "").lower()
            cmd = " ".join(proc.info.get("cmdline") or [])
            age = now - float(proc.info.get("create_time") or now)
        except Exception:
            continue
        if name == "ffplay.exe" and "-f s16le" in cmd and age > max_age:
            try:
                proc.kill()
                log(f"清掉卡死的语音播放器 pid={proc.pid}（{int(age)} 秒）")
            except Exception:
                pass


POWER_FILE = os.path.join(HERE, "data", "tts_power.json")


def tts_power_on() -> bool:
    try:
        with open(POWER_FILE, "r", encoding="utf-8-sig") as handle:
            return bool(json.load(handle).get("on", True))
    except Exception:
        return True


TTS_PAUSE_FILE = os.path.join(HERE, "data", "tts_paused.json")


def tts_paused_by_guard() -> bool:
    try:
        with open(TTS_PAUSE_FILE, "r", encoding="utf-8-sig") as handle:
            return float(json.load(handle).get("until") or 0) > time.time()
    except Exception:
        return False


def _single_instance() -> bool:
    """命名互斥量：第二个守护直接退出，避免两个守护互相抢重启（2026-11-03 见过两份）。"""
    try:
        import ctypes

        # 同控制台/中台：必须 use_last_error，否则判不出已有实例，会起两份守护互相抢重启。
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Global\\pymss_watchdog")
        if ctypes.get_last_error() == 183:  # 已经有一个在跑
            return False
        globals()["_WATCHDOG_MUTEX"] = handle
        return True
    except Exception:
        return True


def main() -> int:
    global _tts_restart_at
    if not _single_instance():
        log("已经有一个守护在跑，本次退出")
        return 0
    _tts_restart_at = time.time()  # 启动前的老错误不算数
    once = "--once" in sys.argv
    log("守护已启动：监控 %d 个服务" % len(SERVICES))
    while True:
        paused_by_guard = tts_paused_by_guard()
        results = []
        targets = list(SERVICES) + capture_targets()
        for item in targets:
            if item["name"] == "语音合成" and paused_by_guard:
                _fail_count[item["name"]] = 0
                results.append((item["name"], True, 0.0, "守护让位中"))
                continue
            try:
                started = time.time()
                up = is_up(item)
                cost = (time.time() - started) * 1000
                if up:
                    _fail_count[item["name"]] = 0
                    _first_down.pop(item["name"], None)
                    results.append((item["name"], True, cost, ""))
                    continue
                _fail_count[item["name"]] = _fail_count.get(item["name"], 0) + 1
                now = time.time()
                since = _first_down.setdefault(item["name"], now)
                marker = str(item.get("marker") or "")
                loading = bool(marker) and process_alive(
                    marker, loose=bool(item.get("marker_loose")))
                budget = LOADING_LIMIT if loading else WARMUP.get(item["name"], DEFAULT_WARMUP)
                if now - since < budget:
                    # 可能只是在加载模型（进程还在就多等，进程没了就按宽限期）
                    results.append((item["name"], False, cost, "启动中"))
                    continue
                results.append((item["name"], False, cost, ""))
                restart(item)
                _fail_count[item["name"]] = 0
                _first_down.pop(item["name"], None)
            except Exception as error:
                log(f"检查 {item['name']} 出错：{error}")
        if mic_stalled() and not once:
            # 只警告不重启：误判一次就是整段音乐被打断，代价比「真坏了晚发现」大得多
            log("麦克风十分钟没音频，可能监听线程死了（只警告，不重启中台，避免打断播放）")
        cleanup_stuck_audio()
        # 端口正常但连续报语音错误，也重启语音合成
        if TTS_ITEM is not None and not paused_by_guard and tts_power_on() and tts_recent_failures() >= 3:
            log(f"语音合成出错 {tts_recent_failures()} 次，重启")
            restart(TTS_ITEM)
            _tts_restart_at = time.time()
        # 每轮都打一条有内容的日志：谁在线、谁慢、谁掉了、谁还在启动
        down = [name for name, up, _ms, _note in results if not up]
        warming = [name for name, up, _ms, note in results if not up and note == "启动中"]
        slow = [(name, ms) for name, up, ms, _note in results if up and ms >= 300]
        worst = max(results, key=lambda row: row[2]) if results else ("", True, 0.0, "")
        stamp = time.strftime("%H:%M:%S")
        log("[检查 %s] %d 个服务 · %s%s%s%s" % (
            stamp, len(results),
            ("全部正常" if not down else "掉线：" + "、".join(down)),
            ("（启动中：" + "、".join(warming) + "）" if warming else ""),
            ("，慢：" + "、".join("%s %dms" % (n, int(m)) for n, m in slow) if slow else ""),
            "，最慢 %s %dms" % (worst[0], int(worst[2])) if worst[0] else "",
        ))
        if once:
            for name, up, ms, note in results:
                suffix = f"（{note}）" if note else ""
                log(f"  {name} {'在线' if up else '离线'} {int(ms)}ms{suffix}")
            broken = [item["name"] for item in targets if not is_up(item)]
            log("检查结果：" + ("全部正常" if not broken else "异常：" + "、".join(broken)))
            return 0 if not broken else 1
        time.sleep(20)


if __name__ == "__main__":
    sys.exit(main())
