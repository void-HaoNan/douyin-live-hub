"""控制台的运行态和小工具：主题可变值、JSON 读写、置顶标记、端口/进程判断、直播设置读写。

P7 拆分产物（第 1b 步）：原来都在 控制台.py 里。控件和服务列表都要用这些东西，
先搬出来，后面拆控件时就不会和主窗口互相 import。

主题值是**可变全局**（换主题时会改），别 `from console_state import ACCENT`——
那样拿到的是当时的字符串副本，换主题不会生效；一律 `import console_state as state` 再 `state.ACCENT`。

主题文件的读写只有一个入口：`lib.theme`。这里只保留运行态的一份（ACCENT / APPEARANCE /
BG_IMAGE …），`load_theme()` / `save_theme()` 都是转手，不自己读写 theme.json。
"""
from __future__ import annotations

import os
import subprocess
import time

from lib import apppaths, settings
from lib import theme as theme_store
from logger import get_logger

log = get_logger("console")

# 可写目录：打包版是 exe 所在目录，源码版是项目根（见 lib/apppaths.py）
HERE = apppaths.app_dir()

# 服务脚本目录：打包版是 exe 旁边的 services/，源码版是项目根
SERVICES_DIR = apppaths.services_dir()

# 服务要用本机 Python 跑：打包版里 sys.executable 是控制台 exe 自己，不能当解释器
PYTHON = apppaths.python_exe()


PYTHONW = apppaths.pythonw_exe()


# 外部程序路径不再在这里缓存常量：一律用时现读 lib/paths（设置改完立刻生效，
# 也不会在换电脑后拿着本机绝对路径去起服务）。2026-11-10（1.1.94）删掉的
# ASTROBOT / GPT_SoVITS / CHORUS / NETEASE / SNOWLUMA / RVC_DIR / SERVICES_JSON
# 早没有人读了——旧版 `D:\QQBOT\启动\services.json` 覆盖块一起删。


# MEDIA（中台地址）跟着 CFG 走，留在 控制台.py 里算，避免这里重复读一次配置


NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)


CONFIG_FILE = os.path.join(HERE, "data", "config.json")


STARTUP_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


STARTUP_NAME = "PYMSSLive"


STARTUP_TARGET = os.path.join(SERVICES_DIR, "start_services.py")


CONSOLE_LOG = os.path.join(HERE, "data", "console.log")


THEME_COLORS = dict(theme_store.ACCENT_COLORS)


THEME_FILE = theme_store.FILE


def load_theme() -> dict:
    """主题文件的唯一入口在 lib.theme；这里只转一手，别处不要再读文件。"""
    return dict(theme_store.values())


def save_theme(data: dict) -> None:
    """合并写入：appearance 和调用方不认识的键都保留。"""
    theme_store.update(data)


def tokens(mode=None) -> dict:
    """当前主题的语义令牌（窗口、卡片、正文、边框…），界面只从这里取色。"""
    return theme_store.palette(mode or RESOLVED, ACCENT, CARD_ALPHA)


def scrollbar_qss() -> str:
    return theme_store.scrollbar_qss(RESOLVED, ACCENT)


# 主题可变值：初值由 控制台.py 启动时用 apply() 覆盖
ACCENT = "#0071e3"
APPEARANCE = "light"
RESOLVED = "light"
CARD_ALPHA = 255
CHAT_FONT = 18.0
COVER_MODE = "square"
BG_IMAGE = ""
COVER_ANGLE = 0

# 中台地址与整份主题：拆出去的 mixin 也要读，所以和 控制台.py 保持同一份
CFG = {}
QUEUE = "http://127.0.0.1:8897"
MEDIA = QUEUE
THEME = {}


def sync_runtime(queue=None, media=None, theme=None) -> None:
    """由 控制台.py 在启动和换主题时调用，把这些可变值同步过来。"""
    global QUEUE, MEDIA, THEME
    if queue:
        QUEUE = str(queue)
        MEDIA = QUEUE
    if media:
        MEDIA = str(media)
    if theme is not None:
        THEME = dict(theme)


#: 直播设置页的开关 → settings.json 的键。2026-11-12 合并：不再有
#: live_toggles.json / live_settings.json / economy.json 三个文件，控制台和插件读同一份。
LIVE_SETTING_KEYS = {
    "welcome": "live.welcome",
    "gift": "live.gift",
    "follow": "live.follow",
    "require_gift": "song.require_gift",
    "moderator_free": "song.moderator_free",
    "song_cost": "song.cost",
    "gift_thanks_voice": "gift.thanks_voice",
}


LIVE_PLATFORM_LABELS = {
    "douyin": {"name": "直播间", "cost": "唱歌费用", "mod": "房管唱歌免费"},
    "bilibili": {"name": "直播间", "cost": "唱歌费用", "mod": "房管唱歌免费"},
}


LIVE_TOGGLE_LABELS = {
    "welcome": "进场欢迎",
    "gift": "礼物感谢",
    "follow": "关注感谢",
    "require_gift": "唱歌礼物",
    "moderator_free": "房管唱歌免费",
}


WINDOW_POS_FILE = os.path.join(HERE, "data", "window_pos.json")


def load_window_pos():
    """读上次退出时的窗口位置；没有就返回 None。"""
    data = _read_json(WINDOW_POS_FILE)
    if "x" in data and "y" in data:
        return int(data["x"]), int(data["y"])
    return None


def save_window_pos(x: int, y: int) -> None:
    _write_json(WINDOW_POS_FILE, {"x": int(x), "y": int(y)})


PIN_FILE = os.path.join(HERE, "data", "window_pin.json")


def apply(accent=None, card_alpha=None, chat_font=None, cover_mode=None,
          bg_image=None, pin_file=None, appearance=None, resolved=None,
          **extra) -> None:
    """换主题时更新这里的一份，控件和主窗口都读同一份。

    appearance / 不认识的键只合并、不丢弃：主题文件里除了界面直接编辑的几项，
    还可能有封面换色、用户自己写进去的配置。
    """
    global ACCENT, APPEARANCE, RESOLVED, CARD_ALPHA, CHAT_FONT, COVER_MODE, BG_IMAGE
    if accent:
        ACCENT = str(accent)
    if card_alpha is not None:
        CARD_ALPHA = int(card_alpha)
    if chat_font is not None:
        CHAT_FONT = float(chat_font)
    if cover_mode:
        COVER_MODE = str(cover_mode)
    if bg_image is not None:
        BG_IMAGE = str(bg_image)
    if appearance:
        APPEARANCE = str(appearance)
        RESOLVED = theme_store.resolve(APPEARANCE)
    if resolved:
        RESOLVED = str(resolved)
    THEME.update({key: value for key, value in {
        "accent": ACCENT, "card_alpha": CARD_ALPHA, "chat_font": CHAT_FONT,
        "cover_mode": COVER_MODE, "bg_image": BG_IMAGE,
        "appearance": APPEARANCE}.items() if value is not None})
    THEME.update(extra)


def _read_json(path: str, default=None) -> dict:
    """读一个 JSON 对象；文件缺失或损坏一律回默认值，绝不抛异常。"""
    from lib import jsonio

    data = jsonio.read_json(path)
    if isinstance(data, dict):
        return data
    return dict(default or {})


def _write_json(path: str, data: dict) -> None:
    """写 JSON；失败打一条就返回，配置文件坏了也不能把界面拖崩。"""
    from lib import jsonio

    try:
        parent = os.path.dirname(path)
        if parent:
            os.makedirs(parent, exist_ok=True)
    except OSError as error:
        print(f"保存配置失败 {path}: {error}")
        return
    if not jsonio.write_json(path, data):
        print(f"保存配置失败 {path}")


def port_open(port: int) -> bool:
    # 本地端口能连就是毫秒级；连不上时 Windows 会一直等到超时（实测 0.25 秒 × 10 个服务
    # = 2.5 秒启动开销），所以给个很短的上限，宁可偶尔漏判也别卡界面。
    from lib import net

    return net.port_open(port, timeout=0.08)


def process_running(marker: str) -> bool:
    """命令行里带 marker 的服务进程在不在。

    只看运行时进程（python/node/astrbot）：不然 AstrBot(astrbot.exe)、SnowLuma(node.exe)
    永远判成「没在跑」，界面点一次启动会再起一份；反过来把 shell 也算进来又会永远判「在跑」。
    """
    runtimes = ("python.exe", "pythonw.exe", "node.exe", "astrbot.exe", "java.exe")
    try:
        import psutil
        for proc in psutil.process_iter(["name", "cmdline"]):
            try:
                name = (proc.info.get("name") or "").lower()
                cmd = " ".join(proc.info.get("cmdline") or [])
            except Exception:
                continue
            if name in runtimes and marker in cmd and "psutil" not in cmd:
                return True
    except Exception:
        pass
    return False


def load_screen_vision() -> bool:
    """屏幕识别默认关：它会定时截屏、调视觉模型，费 CPU 和 API。"""
    return bool(settings.get("screen.enabled"))


def load_commentary() -> bool:
    """游戏解说默认关（见 SCHEMA）：关掉后游戏模式选择不了，也不解说不出声。"""
    return bool(settings.get("commentary.enabled"))


def service_running(item) -> bool:
    """服务在不在跑（判断只有一份：lib.service_health；界面用 0.08 秒快超时）。"""
    from lib import service_health

    return service_health.is_up(item, port_timeout=0.08)

def _kill_tree(pid: int) -> None:
    """连子进程一起杀（分离/RVC 这类子进程不杀干净，端口还会被占着）。"""
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                       capture_output=True, timeout=10,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        pass


def kill_port(port: int) -> None:
    if not port:
        return
    try:
        import psutil
        for conn in psutil.net_connections(kind="tcp"):
            if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN and conn.pid:
                _kill_tree(int(conn.pid))
    except Exception:
        pass


def kill_marker(marker: str, names: tuple = ("python.exe", "pythonw.exe"),
                loose: bool = False) -> None:
    """按命令行标记杀进程。

    默认只认 python 运行时；中台的守护循环是 powershell 跑的，
    要停它得显式传 names=("powershell.exe", ...)，否则永远杀不掉（2026-11-08 踩过）。
    匹配规则和 watchdog 同一套（lib.service_health.marker_match，整词比对），
    不对的话会把 `_burst_hub.py` 这种无关进程一起杀掉。
    """
    if not marker:
        return
    try:
        from lib import service_health

        import psutil
        for proc in psutil.process_iter(["cmdline", "name"]):
            try:
                name = (proc.info.get("name") or "").lower()
                argv = proc.info.get("cmdline") or []
            except Exception:
                continue
            if name in names and service_health.marker_match(argv, marker, loose=loose):
                _kill_tree(proc.pid)
    except Exception:
        pass


def wait_port_closed(port: int, timeout: float = 8.0) -> bool:
    """等端口真的放开，没放开就再补一刀；避免旧进程没死就开新标签，起出两份。"""
    if not port:
        return True
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            import psutil
            listening = any(conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN
                            for conn in psutil.net_connections(kind="tcp"))
        except Exception:
            listening = False
        if not listening:
            return True
        kill_port(port)
        time.sleep(0.4)
    return False


def load_pin_flag() -> bool:
    """上次是不是置顶状态。"""
    return bool(_read_json(PIN_FILE).get("pinned"))


def save_pin_flag(value: bool) -> None:
    """记住置顶状态，下次启动还按这个来。"""
    _write_json(PIN_FILE, {"pinned": bool(value)})


