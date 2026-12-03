"""服务/采集的存活判断：只此一份实现。

为什么单独抽出来：watchdog 用它决定要不要重启，控制台用它画「运行中 / 已停止」。
以前两边各写一套（watchdog 的 `is_up`、console_state 的 `service_running`），
出现过「控制台显示在跑、守护判掉线」和「采集明明在跑却反复拉起」这类现象。

调用方约定：
- watchdog：`is_up(item)` 走默认超时（1.5 秒，宁可慢也别误判）；
- 控制台：`is_up(item, port_timeout=0.08)` 走快超时（界面每几秒刷一次，不能卡）。
"""
from __future__ import annotations

import json
import os
import socket
import time
import urllib.request

HUB_HEALTH = "http://127.0.0.1:8897/health"

#: 只有这些「运行时」进程才算服务本体：否则任何命令行里提到服务名的 shell
#: （cmd / powershell / 我们自己）都会被当成服务在跑，永远判不出掉线。
RUNTIME_NAMES = ("python.exe", "pythonw.exe", "node.exe", "astrbot.exe", "java.exe")

#: 中台 health 里 last_event 超过这个秒数就算没在推进（只是报警，不当掉线）
EVENT_STALE_SECONDS = 180


def marker_match(argv, marker: str, loose: bool = False) -> bool:
    """这条命令行是不是在跑 marker 对应的服务：按参数名/目录名整词比对，不是子串。

    2026-11-09：以前判活和清残留都按「cmdline 里含 marker」认进程，`hub.py` 会命中
    压测脚本 `_burst_hub.py`，`api_v2.py` 会命中 `api_v2.py.bak`，重启时把无辜进程
    一起杀掉。现在按整词比对：
    - 参数文件名正好等于 marker（`hub.py` / `api_v2.py` / `index.mjs`）；
    - marker 没有扩展名时，再按去掉 `.exe` 的进程名（`astrbot` → `astrbot.exe`）
      和路径里的目录名（网易云的 marker 就是目录名 `netease-api`）比对。

    `loose=True` 只给命令行里没有文件参数的进程用（桌宠是 `pythonw -c runpy…`），
    保持旧的子串判据，否则永远认不出来。
    """
    target = str(marker or "").strip().strip('"').strip("'").lower()
    if not target:
        return False
    args = [str(arg).strip().strip('"').strip("'") for arg in (argv or [])]
    if loose:
        return target in " ".join(args).lower()
    has_ext = "." in target
    for arg in args:
        base = os.path.basename(arg).lower()
        if base == target:
            return True
        if has_ext:
            continue
        if base.rsplit(".", 1)[0] == target:
            return True
        for part in arg.replace("/", "\\").split("\\")[:-1]:
            if part.lower() == target:
                return True
    return False


def runs_script(argv, name: str) -> bool:
    """这条命令行是不是在跑指定脚本（标记匹配的实现见 marker_match）。"""
    return marker_match(argv, name)


def port_alive(port: int, timeout: float = 1.5) -> bool:
    """本地端口有没有在监听。"""
    if not port:
        return False
    with socket.socket() as sock:
        sock.settimeout(timeout)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def wait_port(port: int, timeout: float | None = None, interval: float = 2.0,
              on_wait=None, every: float = 60.0) -> bool:
    """等端口开：timeout=None 表示一直等（背景歌单等网易云就是这么用的）。

    为什么要有这个：以前只等 120 秒，超时就永远不再开自动播放，
    面板却还显示「开」，用户看到歌单开着、歌却一直不出（2026-11-08 实测）。
    """
    waited = 0.0
    reported = -1.0
    while True:
        if port_alive(port):
            return True
        if timeout is not None and waited >= timeout:
            return False
        if on_wait is not None and waited - reported >= every:
            on_wait(waited)
            reported = waited
        time.sleep(interval)
        waited += interval


def http_alive(url: str, timeout: float = 6.0) -> bool:
    """HTTP 接口能不能通（能读到正文才算通）。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            resp.read(4096)
        return True
    except Exception:  # noqa: BLE001 - 探测失败就是不通，不需要细分
        return False


#: 进程存活结果缓存：psutil 遍历全机进程一次要几十毫秒，控制台以前每秒对每个服务查一遍。
#: 3 秒缓存对「掉线重启」没有影响（watchdog 本身 20 秒一轮）。
_PROC_CACHE: dict = {}
_PROC_TTL = 3.0


def process_alive(marker: str, runtime_names: tuple = RUNTIME_NAMES,
                  loose: bool = False) -> bool:
    """命令行里带 marker 的服务进程在不在（结果缓存 3 秒）。

    按运行时名过滤：既不会把 cmd/powershell 里的启动命令当成服务，
    也不会漏掉 astrbot.exe / node.exe 这类非 python 服务。
    匹配规则见 marker_match（整词比对；`loose=True` 给桌宠这种没有文件参数的进程）。
    """
    if not marker:
        return False
    now = time.time()
    key = (marker, bool(loose))
    cached = _PROC_CACHE.get(key)
    if cached and now - cached[0] < _PROC_TTL:
        return cached[1]
    result = _process_alive_uncached(marker, runtime_names, loose=loose)
    _PROC_CACHE[key] = (now, result)
    return result


def _process_alive_uncached(marker: str, runtime_names: tuple = RUNTIME_NAMES,
                            loose: bool = False) -> bool:
    try:
        import psutil
    except Exception:  # noqa: BLE001 - 没 psutil 就当判不出
        return False
    for proc in psutil.process_iter(["name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            argv = proc.info.get("cmdline") or []
            cmd = " ".join(argv)
        except Exception:  # noqa: BLE001, S112 - 进程刚退，跳过
            continue
        if name not in runtime_names:
            continue
        if not cmd or not marker_match(argv, marker, loose=loose):
            continue
        if "psutil" in cmd:      # 排掉自己（诊断脚本也带 psutil）
            continue
        return True
    return False


def hub_healthy(url: str = HUB_HEALTH, timeout: float = 6.0) -> bool:
    """中台的 /health：ok 为真、且事件没有长时间不推进。"""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception:  # noqa: BLE001 - 连不上就是没起
        return False
    if not data.get("ok"):
        return False
    age = data.get("last_event")
    return age is None or age < EVENT_STALE_SECONDS


def capture_up(key: str) -> bool:
    """采集进程在跑、而且状态文件还在刷新。"""
    import capture_supervisor

    return capture_supervisor.alive(key) and not capture_supervisor.hung(key)


def is_up(item: dict, port_timeout: float = 1.5) -> bool:
    """一个服务条目是否「在跑」。字段和 watchdog.SERVICES / 控制台 SERVICES 一致。"""
    if not item:
        return False
    if item.get("capture"):
        return capture_up(item["capture"])
    if item.get("name") == "直播中台" and hub_healthy():
        return True
    # 端口可能被别的程序占着（2026-11-08：直播伴侣占了 6185，守护照样报 AstrBot 正常）。
    # 标了 marker_strict 的服务只认自己的进程，端口通不通不算数。
    loose = bool(item.get("marker_loose"))
    if item.get("marker_strict"):
        return bool(item.get("marker")) and process_alive(item["marker"], loose=loose)
    if item.get("probe") and http_alive(item["probe"]):
        return True
    if item.get("port") and port_alive(item["port"], timeout=port_timeout):
        return True
    return bool(item.get("marker")) and process_alive(item["marker"], loose=loose)
