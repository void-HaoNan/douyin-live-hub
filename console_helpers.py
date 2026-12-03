"""控制台的服务清单与系统小工具：起服务、开终端、HTTP 读写、日志、开机自启、图标、几位开关的读写。

P7 拆分产物（第 2 步）：原来都在 控制台.py 里。依赖方向是单向的：
console_helpers → console_state（路径常量）/ console_icons，不会反向 import 主窗口。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter

from console_state import (
    CONSOLE_LOG,
    NO_WINDOW,
    PYTHON,
    SERVICES_DIR,
    STARTUP_KEY,
    STARTUP_NAME,
    STARTUP_TARGET,
)
from lib import apppaths, settings

# 桌宠的启动命令和「在不在跑」的判据只有 watchdog 那一份实现，
# 这里直接引用，避免两边各写一套（2026-11-06 就是因为这里还写着 `-m pet`，
# 绿色版已经改用 runpy 启动，控制台上的桌宠灯一直不亮）。
from watchdog import PET_MARKER, _hub_env, clear_stale_pet_lock, pet_command, pet_dir

# 启动首帧标志：窗口还没画出来之前，本地中台大概率也没起，这时候去请求就是干等超时。
# 实测控制台构造期有 6 个串行请求，每个等满 2 秒，启动慢了 13 秒（2026-11-06）。
_BOOTING = True


def finish_boot() -> None:
    """首帧画完后调用：之后 get_json 恢复正常超时。"""
    global _BOOTING
    _BOOTING = False


def get_json(url: str, timeout: float | None = None) -> dict:
    """读一个 JSON 接口；拿不到就返回空 dict，绝不抛异常。

    timeout 单独给的时候按它算——设置页这种「一打开就要连发好几个请求」的地方
    必须传短超时，否则中台慢一点就是每个 2 秒，加起来能把界面卡成白屏。
    """
    if timeout is None:
        # 启动期只给 0.08 秒：中台在就秒回，不在就立刻用默认值，别把窗口卡住
        timeout = 0.08 if _BOOTING else 2
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8", "ignore"))
    except Exception:
        return {}


def post(url: str) -> None:
    try:
        request = urllib.request.Request(url, data=b"{}", headers={"Content-Type": "application/json"})
        urllib.request.urlopen(request, timeout=4).read()
    except Exception:
        pass


def post_json(url: str, payload: dict) -> dict:
    request = urllib.request.Request(
        url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        return json.loads(response.read().decode("utf-8"))


STARTUP_SHORTCUT = os.path.join(
    os.environ.get("APPDATA", os.path.expanduser("~")),
    "Microsoft", "Windows", "Start Menu", "Programs", "Startup", "直播服务.lnk")


def autostart_sources() -> list:
    """列出当前实际存在的自启入口：registry / shortcut。"""
    found = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY) as key:
            value, _ = winreg.QueryValueEx(key, STARTUP_NAME)
        if value:
            found.append("registry")
    except OSError:
        pass
    if os.path.isfile(STARTUP_SHORTCUT):
        found.append("shortcut")
    return found


def load_autostart() -> bool:
    """开机自启：注册表或启动文件夹里任意一个存在就算开着。"""
    return bool(autostart_sources())


def _remove_shortcut() -> bool:
    try:
        if os.path.isfile(STARTUP_SHORTCUT):
            os.remove(STARTUP_SHORTCUT)
        return True
    except OSError:
        return False


def set_autostart(enabled: bool) -> bool:
    """开：写注册表；关：注册表和启动文件夹都清掉。"""
    ok = True
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, STARTUP_KEY, 0,
                            winreg.KEY_SET_VALUE) as key:
            if enabled:
                command = '"%s" "%s"' % (sys.executable, STARTUP_TARGET)
                winreg.SetValueEx(key, STARTUP_NAME, 0, winreg.REG_SZ, command)
            else:
                try:
                    winreg.DeleteValue(key, STARTUP_NAME)
                except FileNotFoundError:
                    pass
    except OSError:
        ok = False
    if enabled:
        _remove_shortcut()      # 只留注册表一条，避免重复启动
    else:
        ok = _remove_shortcut() and ok
    return ok and load_autostart() == enabled


def log_action(action: str, ok: bool, detail: str = "") -> None:
    """控制台的开关动作都落一行日志：不管成败都写，出问题能回头查。

    只写判断结果，不写界面文案；ok=False 的连原因一起记。
    """
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    line = "%s [%s] %s%s" % (stamp, "成功" if ok else "失败", action,
                             ("：" + str(detail)[:120]) if detail else "")
    try:
        os.makedirs(os.path.dirname(CONSOLE_LOG), exist_ok=True)
        with open(CONSOLE_LOG, "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except Exception:
        pass
    try:
        print(line, flush=True)
    except Exception:
        pass


def _desktop_icon():
    """窗口/托盘图标：屏幕矢量图标，和采集界面同一份文件。"""
    from PySide6.QtCore import QByteArray
    from PySide6.QtGui import QIcon, QPixmap
    from PySide6.QtSvg import QSvgRenderer
    path = os.path.join(apppaths.res_dir(), "assets", "icons", "desktop.svg")
    try:
        with open(path, "r", encoding="utf-8") as handle:
            markup = handle.read().replace("currentColor", "#1d1d1f")
        renderer = QSvgRenderer(QByteArray(markup.encode("utf-8")))
        pix = QPixmap(64, 64)
        pix.fill(Qt.transparent)
        painter = QPainter(pix)
        renderer.render(painter)
        painter.end()
        return QIcon(pix)
    except Exception:
        return QIcon()


def load_mic_reply_all() -> bool:
    """麦克风是不是每句都回：开了就不管有没有叫名字。"""
    return bool(settings.get("mic.reply_all"))


def set_mic_reply_all(value: bool) -> None:
    """麦克风每句都回：只写设置注册表。"""
    settings.set("mic.reply_all", bool(value))


def load_mic_enabled() -> bool:
    """控制台开关：读不读麦克风。默认开。"""
    return bool(settings.get("mic.enabled"))


def load_desktop_enabled() -> bool:
    """电脑声音默认关：没主动开就不去听回环，省 CPU 也免得把系统声音当主播说话。"""
    return bool(settings.get("desktop.enabled"))


def save_mic_enabled(on: bool) -> None:
    """读麦克风开关：只写设置注册表。"""
    settings.set("mic.enabled", bool(on))


def load_reply_voice() -> bool:
    """回复方式：True 语音，False 只出文字。没设置过按语音（见 SCHEMA）。"""
    return bool(settings.get("voice.reply"))


def save_reply_voice(voice: bool) -> None:
    """回复方式：只写设置注册表。"""
    settings.set("voice.reply", bool(voice))


PET_CONFIG_DIRS = (
    os.path.join(os.environ.get("APPDATA", ""), "dsh-pet-standalone-webm-chat"),
    os.path.join(os.environ.get("APPDATA", ""), "dsh-pet-standalone"),
)


def sync_pet_speech_gap(min_gap: float, max_gap: float) -> list:
    """把桌宠自主说话的间隔也按「说话频率」调好：写进它的配置，返回写成功的路径。

    桌宠自己有一套 self_talk_min_interval / self_talk_max_interval，
    以前面板上的「说话频率」只管中台，桌宠那边照旧，才会出现「面板调了它还是话多」。
    """
    written = []
    stamp = time.strftime("%Y%m%d-%H%M%S")
    for folder in PET_CONFIG_DIRS:
        path = os.path.join(folder, "config.json")
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8-sig") as handle:
                data = json.load(handle)
            data["self_talk_min_interval"] = round(float(min_gap), 1)
            data["self_talk_max_interval"] = round(float(max_gap), 1)
            backup = f"{path}.bak-speechgap-{stamp}"
            if not os.path.exists(backup):
                with open(path, "rb") as src, open(backup, "wb") as dst:
                    dst.write(src.read())
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2)
            os.replace(tmp, path)
            written.append(path)
        except Exception as error:  # noqa: BLE001 - 写不进去不能影响面板
            print(f"[说话频率] 同步桌宠间隔失败：{path} {error}")
    return written


def load_chat_frequency() -> str:
    """说话频率：quiet / normal / chatty。"""
    return str(settings.get("chat.frequency") or "quiet")


def save_chat_frequency(value: str) -> None:
    settings.set("chat.frequency", str(value or "quiet"))


def load_chat_recall() -> bool:
    """桌宠设置：会不会自己挑梗聊。默认开。"""
    return bool(settings.get("chat.recall"))


def save_chat_recall(on: bool) -> None:
    settings.set("chat.recall", bool(on))


NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)

# 点「启动服务」后等多久核对进程是否出现（写进 data/console.log，出问题能回查）
VERIFY_SECONDS = 12.0


def _process_seen(marker: str, seconds: float = VERIFY_SECONDS,
                  loose: bool = False) -> bool:
    """等一会儿看命令行里带 marker 的**服务进程**有没有出现。

    以前启动完就完事，起没起全靠过一会儿看界面：TTS 要跑两分钟、AstrBot 要两分钟，
    中间被守护杀掉也看不出来。现在硬校验一次，结果落 console.log。
    只看运行时进程（python/node/astrbot…），不然 cmd/powershell 的启动命令也会被算进来。
    """
    if not marker:
        return True
    try:
        import psutil
    except Exception:  # noqa: BLE001 - 没有 psutil 就不校验，不能因此拦住启动
        return True
    runtimes = ("python.exe", "pythonw.exe", "node.exe", "astrbot.exe", "java.exe")
    from lib import service_health

    deadline = time.time() + seconds
    while True:
        for proc in psutil.process_iter(["name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                argv = proc.info.get("cmdline") or []
                cmd = " ".join(argv)
            except Exception:
                continue
            if name in runtimes and service_health.marker_match(argv, marker, loose=loose) \
                    and "psutil" not in cmd:
                return True
        if time.time() >= deadline:
            return False
        time.sleep(0.5)


def _service_log_path(title: str) -> str:
    """服务日志：打包版把子进程输出写到这里，关掉窗口也留证据。"""
    try:
        from lib import apppaths

        base = os.path.join(apppaths.app_dir(), "data", "services")
    except Exception:  # noqa: BLE001 - 取不到目录就退回当前目录
        base = os.path.join(os.getcwd(), "data", "services")
    try:
        os.makedirs(base, exist_ok=True)
    except OSError:
        base = os.getcwd()
    safe = "".join(ch for ch in title if ch not in r'\/:*?"<>|').strip() or "service"
    return os.path.join(base, safe + ".log")


def _child_env(env: dict | None = None) -> dict:
    """给子进程一套干净环境：临时目录指到包内，Python 相关变量全清掉。

    实测 GPS-SoVITS 起不来时报 `No usable temporary directory found in [...]`，
    是启动器把 TMP/TEMP 传坏了；同时 `PYTHONPATH/PYTHONHOME` 之类一旦继承过去，
    外部 Python（GPT-SoVITS 是 3.10、AstrBot 是 uv 装的）会加载到错的库。
    具体规则见 lib/apppaths.child_env()。
    """
    try:
        from lib import apppaths

        return apppaths.child_env(env)
    except Exception:  # noqa: BLE001 - 取不到就原样返回，不能拦住启动
        return dict(env if env is not None else os.environ)


def _launch_window(title: str, workdir: str, argv: list, marker: str = "", env: dict | None = None) -> None:
    """启动一个服务进程，并核对它真的起来了。

    实测踩过的坑：
    - 打包版是 GUI 进程，没有终端会话，`wt.exe new-tab` **静默无效**；
    - 绕 `cmd /c "…"` 传整条命令时，外层引号会让 cmd 剥掉内层引号，带引号的
      exe 路径变成 `\"C:\\...\"`，命令整条不执行；
    - 开 `CREATE_NEW_CONSOLE` 窗口去跑外部程序（GPT-SoVITS / AstrBot / node）时，
      窗口会在服务还没监听端口前就消失，**看不到任何报错**；
    - 子进程继承来的 TMP/TEMP 可能不可用（GPT-SoVITS 直接报 no usable temporary directory）。
    所以打包版改成：干净环境 + 输出重定向到 `data/services/<服务名>.log` + 不显示窗口。
    发出去之后按 marker 核对进程是否出现，结果写 `data/console.log`。
    """
    try:
        from lib import apppaths

        packaged = apppaths.packaged()
    except Exception:  # noqa: BLE001 - 判断不出来就按源码版走
        packaged = False
    # 设置里「服务窗口」关掉时，一个窗口都不弹：输出写 data/services/<服务名>.log。
    # 开着就照旧开终端标签（默认行为，方便调试）。
    try:
        from lib import service_window

        if not service_window.show_windows():
            try:
                service_window.launch_hidden(title, argv, workdir, _child_env(env) if packaged else env)
            except OSError as error:
                log_action(f"启动 {title}", False, str(error))
                return
            seen = _process_seen(marker)
            log_action(f"启动 {title}", seen,
                       "" if seen else f"没看到进程（日志 {service_window.log_path(title)}）")
            return
    except Exception:  # noqa: BLE001 - 开关读不到就按原来的「开窗口」走
        pass

    # 2026-11-07 用户要求：启动服务必须看得见日志窗口（和旧项目一样用终端标签）。
    # 以前打包版直接判成「wt 无效」去开隐藏窗口，任务栏里什么都没有。
    command = subprocess.list2cmdline([str(item) for item in argv])
    inner = f"title {title} && cd /d {workdir} && {command} & exit /b 0"
    try:
        subprocess.Popen(["wt.exe", "-w", "-1", "new-tab", "--title", title, "cmd", "/c", inner],
                         creationflags=NO_WINDOW,
                         env=_child_env(env) if packaged else env)
        try:
            from lib import apppaths

            # 用户要求：服务窗口单独开，开完立刻最小化，别挡视线
            apppaths.minimize_window(title)
        except Exception:  # noqa: BLE001, S110 - 最小化失败不影响启动
            pass
        seen = _process_seen(marker)
        log_action(f"启动 {title}", seen,
                   "" if seen else f"{int(VERIFY_SECONDS)} 秒内没看到进程")
        return
    except OSError:
        pass   # 没有 wt 的老系统，退回下面的兜底
    if packaged:
        env = _child_env(env)
        log_path = _service_log_path(title)
        try:
            handle = open(log_path, "ab", buffering=0)  # noqa: SIM115 - 句柄只用于 Popen，随后关闭
        except OSError:
            handle = None
        try:
            subprocess.Popen(list(argv), cwd=workdir, env=env,
                             stdin=subprocess.DEVNULL,
                             stdout=handle, stderr=subprocess.STDOUT if handle else None,
                             creationflags=NEW_CONSOLE if handle is None else NO_WINDOW)
        except OSError as error:
            log_action(f"启动 {title}", False, str(error))
            return
        finally:
            if handle is not None:
                handle.close()
        seen = _process_seen(marker)
        log_action(f"启动 {title}", seen,
                   "" if seen else f"{int(VERIFY_SECONDS)} 秒内没看到进程（日志 {log_path}）")
        return
    command = subprocess.list2cmdline([str(item) for item in argv])
    inner = f"title {title} && cd /d {workdir} && {command} & exit /b 0"
    try:
        subprocess.Popen(["wt.exe", "-w", "-1", "new-tab", "--title", title, "cmd", "/c", inner],
                         creationflags=NO_WINDOW)
    except OSError:
        try:
            subprocess.Popen(list(argv), cwd=workdir, env=env,
                             creationflags=NEW_CONSOLE or NO_WINDOW)
        except OSError as error:
            log_action(f"启动 {title}", False, str(error))
            return
    seen = _process_seen(marker)
    log_action(f"启动 {title}", seen, "" if seen else f"{int(VERIFY_SECONDS)} 秒内没看到进程")


def start_chorus() -> None:
    """翻唱中间层：插件托管时由 AstrBot 拉起；这里只做面板上的手动重启。

    2026-11-09 起不再用 start_supervisor.ps1：守护会在插件关掉中间层后再拉起来，
    关 AstrBot 也留进程。手动重启走 scripts\\start.ps1，停的时候整棵树一起收。
    """
    chorus_dir = _path_setting("path.chorus_dir")
    rvc_root = _path_setting("path.rvc_dir")
    if not chorus_dir:
        log_action("启动 翻唱中间层", False, _blocked_hint("path.chorus_dir"))
        return
    env = os.environ.copy()
    env["CHORUS_RVC_ROOT"] = rvc_root
    env["CHORUS_PYTHON"] = PYTHON
    env.pop("CHORUS_PARENT_PID", None)  # 手动起的这份不挂父进程看护
    launch_console("翻唱中间层3333", chorus_dir,
                   ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                    os.path.join("scripts", "start.ps1")],
                   "app.py", env)

def launch_console(title: str, workdir: str, argv: list, marker: str = "",
                   env: dict | None = None) -> None:
    """开一个窗口跑服务；日志在窗口里。argv 是列表，不拼字符串。"""
    _launch_window(title, workdir, argv, marker, env)


def launch_terminal_ps(title: str, workdir: str, script: str, marker: str = "") -> None:
    _launch_window(title, workdir,
                   ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script],
                   marker)


def _launch_pet() -> None:
    """桌宠：无窗口的 GUI 进程，输出同样落日志，起没起一样要核对。"""
    workdir = pet_dir()
    if not workdir:
        log_action("启动 桌宠", False, _blocked_hint("path.pet_dir"))
        return
    log_path = _service_log_path("桌宠")
    clear_stale_pet_lock()  # 上次异常退出留下的实例锁会直接把新实例挡回去
    try:
        handle = open(log_path, "ab", buffering=0)  # noqa: SIM115 - 句柄只用于 Popen，随后关闭
    except OSError:
        handle = None
    try:
        subprocess.Popen(pet_command(), cwd=workdir,
                         stdin=subprocess.DEVNULL,
                         stdout=handle, stderr=subprocess.STDOUT if handle else None,
                         creationflags=NO_WINDOW)
    except OSError as error:
        log_action("启动 桌宠", False, str(error))
        return
    finally:
        if handle is not None:
            handle.close()
    # 判据必须和 watchdog 用同一个 PET_MARKER：桌宠是 runpy 起的，
    # 命令行里没有 "-m pet"，以前用那个字符串永远匹配不到，于是每次都假报
    # 「12 秒内没看到进程」（2026-11-08 实测，进程其实在跑）
    seen = _process_seen(PET_MARKER, loose=True)
    log_action("启动 桌宠", seen, "" if seen else f"{int(VERIFY_SECONDS)} 秒内没看到进程")


def _path_setting(key: str) -> str:
    """读外部程序路径（统一走 lib/paths）；没设置就是空串，不拿本机绝对路径兜底。"""
    try:
        from lib import paths

        return paths.get(key.removeprefix("path."))
    except Exception:  # noqa: BLE001 - 设置读不到按没设置处理
        return ""


def missing_path(item: dict) -> str:
    """这个服务缺哪项路径设置（空串=齐了）。面板画「未设置」也用这一份判断。"""
    key = str(item.get("needs") or "")
    if not key:
        return ""
    return "" if _path_setting(key) else key


def _blocked_hint(key: str) -> str:
    return f"未设置「{key}」：先去「设置 → 依赖路径」指一下"


def _start_or_hint(name: str, key: str, action) -> None:
    """路径没设置就不硬起：记一条日志，面板那一行同时标成「禁用 + 原因」。"""
    if not _path_setting(key):
        # 「没装」不是「坏了」：以前记成 [失败]，新装用户以为出问题（2026-11-11）
        log_action(f"跳过 {name}（未安装）", True, _blocked_hint(key))
        return
    action()


def _astrbot_exe() -> str:
    """AstrBot 主程序：设置里的优先；没设置就按 uv 的默认位置猜（跟着用户走，不是盘符）。"""
    return _path_setting("path.astrbot_exe") or os.path.join(
        os.path.expanduser("~"), ".local", "bin", "astrbot.exe")


def _astrbot_root() -> str:
    """AstrBot 的根目录：cwd 下必须有 `.astrbot`，AstrBot 只认这个标记。

    踩过两次：拿 exe 所在目录、拿 ~/data 当根都不行，AstrBot 直接退出并报
    「is not a valid AstrBot root directory」。真正的根是用户主目录（`~/.astrbot` 在那），
    插件和配置在 `<根>/data/` 下面。
    """
    configured = _path_setting("path.astrbot_root")
    if configured and os.path.isdir(configured):
        return configured
    home = os.path.expanduser("~")
    if os.path.exists(os.path.join(home, ".astrbot")):
        return home
    return os.path.dirname(_astrbot_exe())


def _start_tts() -> None:
    tts_dir = _path_setting("path.tts_dir")
    launch_console("语音合成9880", tts_dir,
                   [os.path.join(tts_dir, "env", "python.exe"), "api_v2.py"], "api_v2.py")


def _start_netease() -> None:
    netease_dir = _path_setting("path.netease_dir")
    launch_terminal_ps("网易云接口3003", netease_dir,
                       os.path.join(netease_dir, "start.ps1"), "netease-api")


def _start_rvc() -> None:
    rvc_dir = _path_setting("path.rvc_dir")
    launch_console("RVC7897", rvc_dir,
                   [os.path.join(rvc_dir, "runtime", "python.exe"),
                    "-I", "webui.py", "--pycmd",
                    os.path.join("runtime", "python.exe"),
                    "--port", "7897",
                    # 不开浏览器：gradio 默认 inbrowser=True，
                    # 一起服务就弹 Edge，还会撞「提升权限实例」的冲突框
                    "--noautoopen"],
                   "webui.py")


def _start_astrbot() -> None:
    launch_console("AstrBot6186", _astrbot_root(), [_astrbot_exe(), "run"], "astrbot",
                   env=_hub_env())


def _start_snowluma() -> None:
    snowluma = _path_setting("path.snowluma_dir")
    launch_console("SnowLuma5099", snowluma,
                   [os.path.join(snowluma, "node.exe"), "index.mjs"],
                   "index.mjs",
                   env={**os.environ, "SNOWLUMA_ACCEPT_EULA": "1",
                        "SNOWLUMA_ACCEPT_PRIVACY": "1"})


SERVICES = [
    # 中台放第一个：Windows Terminal 的窗口标题跟第一个/活动标签走，
    # 守护排前面的话整个窗口标题会显示成「大肥鱼守护」（2026-11-07 用户反馈）
    # tier：数字小的先起（和 lib/service_priority 的排序口径一致，见 start_order()）
    {"id": "hub", "name": "直播中台", "port": 8897, "marker": "hub.py", "tier": 0,
     "start": lambda: launch_console("大肥鱼直播中台8897", SERVICES_DIR,
                                     ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
                                      "-File", os.path.join(SERVICES_DIR, "hub_supervisor.ps1")],
                                     "hub.py")},
    {"id": "watchdog", "name": "守护", "port": 0, "marker": "watchdog.py", "tier": 9,
     "start": lambda: launch_console("大肥鱼守护", SERVICES_DIR,
                                     [PYTHON, "-X", "utf8", "watchdog.py"], "watchdog.py")},
    {"id": "embed", "name": "记忆检索", "port": 8899, "marker": "embed_server.py", "tier": 2,
     "start": lambda: launch_console("本地嵌入8899", SERVICES_DIR,
                                     [PYTHON, "-X", "utf8", "embed_server.py"], "embed_server.py")},
    {"id": "tts", "name": "语音合成", "port": 9880, "marker": "api_v2.py", "tier": 3,
     "needs": "path.tts_dir",
     "start": lambda: _start_or_hint("语音合成", "path.tts_dir", _start_tts)},
    {"id": "netease", "name": "网易云接口", "port": 3003, "marker": "netease-api", "tier": 0,
     "needs": "path.netease_dir",
     "start": lambda: _start_or_hint("网易云接口", "path.netease_dir", _start_netease)},
    {"id": "chorus", "name": "翻唱中间层", "port": 3333, "marker": "app.py", "tier": 3,
     "needs": "path.chorus_dir",
     "start": start_chorus},
    {"id": "rvc", "name": "RVC 变声", "port": 7897, "marker": "webui.py", "tier": 3,
     "needs": "path.rvc_dir",
     "start": lambda: _start_or_hint("RVC 变声", "path.rvc_dir", _start_rvc)},
    {"id": "astrbot", "name": "AstrBot", "port": 6186, "marker": "astrbot", "marker_strict": True,
     "tier": 4,
     "start": _start_astrbot},
    {"id": "snowluma", "name": "SnowLuma", "port": 5099, "marker": "index.mjs", "tier": 4,
     "needs": "path.snowluma_dir",
     "start": lambda: _start_or_hint("SnowLuma", "path.snowluma_dir", _start_snowluma)},
    {"id": "pet", "name": "桌宠", "port": 0, "marker": PET_MARKER, "keep": True, "tier": 6,
     "needs": "path.pet_dir", "marker_loose": True, "start": _launch_pet},
]


def start_order() -> list:
    """按优先级排好的服务清单（数字小的先起）。

    为什么必须排：旧实现照 SERVICES 的书写顺序起，AstrBot/QQ 排在最后；
    点「启动直播」时通知文件已经写好，插件却在 QQ 连上之前把 3 次重试耗光了
    （2026-11-10 实测：14:02/14:04 两次通知因 ApiNotAvailable 丢弃）。
    守护故意排最后：它一起来就会自己拉起缺的服务，先起它会和控制台各拉一份
    （同一天看到两份 RVC webui.py 就是这么来的）。
    """
    return sorted(SERVICES, key=lambda item: int(item.get("tier", 5)))

# RVC 开关关掉时：服务列表里直接不出现（控制台不显示、启动服务也不会拉起）
if not settings.rvc_enabled():
    SERVICES = [item for item in SERVICES if item.get("id") != "rvc"]


STOP_PORTS = [item["port"] for item in SERVICES if item.get("port")]


