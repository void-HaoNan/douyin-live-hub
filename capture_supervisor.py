"""采集进程的管家：B站 / 抖音 共用一套「起、停、判活、判卡死」。

为什么要有这一层：以前两边各写一份判断（hub 里一份、watchdog 里一份、控制台又是一套），
任何一处漏判就会多起一个采集，两个进程连同一个房间，每条弹幕都进来两遍
（2026-11-08 现场）。现在只认这里的实现，别处一律调用。

约定：
- 每个采集是一个独立进程，脚本在 CAPTURES[key]["script"]；
- 进程一起来就写 pid，之后每 5 秒写一次状态文件（见各采集脚本）；
- 「活着」= pid 文件里的进程还在、命令行对得上；「卡死」= 进程在、状态文件超过 STALE 秒没更新。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")

#: 采集清单：脚本、状态文件、显示名。加一家只在这里加一行。
CAPTURES = {
    "douyin": {"script": "douyin_capture.py", "label": "抖音采集",
               "status": "douyin_status.json", "pid": "douyin_capture.pid"},
    "bilibili": {"script": "bili_capture.py", "label": "B站采集",
                 "status": "bili_status.json", "pid": "bili_capture.pid"},
}

#: 状态文件超过这么久没更新就算卡死（采集脚本每 5 秒写一次）
STALE_SECONDS = 180.0


def _path(key: str, kind: str) -> str:
    return os.path.join(DATA, CAPTURES[key][kind])


def status_path(key: str) -> str:
    return _path(key, "status")


def pid_path(key: str) -> str:
    return _path(key, "pid")


def label(key: str) -> str:
    return CAPTURES.get(key, {}).get("label", key)


def _read_pid(key: str) -> int:
    try:
        with open(pid_path(key), "r", encoding="utf-8") as handle:
            return int(handle.read().strip())
    except (OSError, ValueError):
        return 0


def alive(key: str) -> bool:
    """pid 文件里的进程还活着、而且命令行里确实是这个采集脚本。"""
    pid = _read_pid(key)
    if not pid:
        return False
    script = CAPTURES[key]["script"]
    try:
        import psutil

        return script in " ".join(psutil.Process(pid).cmdline())
    except Exception:  # noqa: BLE001 - 进程没了/没权限都按「不在」处理
        return False


def hung(key: str) -> bool:
    """进程在、状态文件却很久没更新：连接卡死。没有状态文件不判。"""
    try:
        age = time.time() - os.path.getmtime(status_path(key))
    except OSError:
        return False
    return age > STALE_SECONDS


def status(key: str) -> dict:
    try:
        with open(status_path(key), "r", encoding="utf-8") as handle:
            return json.load(handle) or {}
    except (OSError, ValueError):
        return {}


def spawn(key: str, wait: float = 8.0) -> bool:
    """拉起一个采集进程；拉起后等它写 pid（最多 wait 秒）。"""
    script = os.path.join(HERE, CAPTURES[key]["script"])
    if not os.path.isfile(script):
        return False
    env = dict(os.environ)
    env.setdefault("PYMSS_DATA_DIR", DATA)
    os.makedirs(DATA, exist_ok=True)
    output_path = os.path.join(DATA, key + "_capture_output.log")
    try:
        with open(output_path, "a", encoding="utf-8") as output:
            subprocess.Popen([sys.executable, "-X", "utf8", script], cwd=HERE,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                             close_fds=True, env=env, stdout=output,
                             stderr=subprocess.STDOUT)
    except OSError:
        return False
    deadline = time.time() + wait
    while time.time() < deadline:
        if alive(key):
            return True
        time.sleep(0.5)
    return alive(key)


def _mark_stopped(key: str) -> None:
    current = status(key)
    current.update({"pid": _read_pid(key), "alive": False, "connected": False,
                    "phase": "stopped", "at": time.time()})
    try:
        with open(status_path(key), "w", encoding="utf-8") as handle:
            json.dump(current, handle, ensure_ascii=False)
    except OSError:
        pass


def kill(key: str) -> bool:
    """杀掉一个采集进程（按 pid 文件，不误伤别的 python）。"""
    if not alive(key):
        _mark_stopped(key)
        try:
            os.remove(pid_path(key))
        except OSError:
            pass
        return False
    try:
        import psutil

        proc = psutil.Process(_read_pid(key))
        proc.kill()
        proc.wait(timeout=5)
    except Exception:  # noqa: BLE001, S110 - 已经退了/没权限都算停掉
        pass
    _mark_stopped(key)
    try:
        os.remove(pid_path(key))
    except OSError:
        pass
    return True


def want(key: str) -> bool:
    """当前配置下要不要盯这个平台：模式选中了、房间号也填了。"""
    try:
        import config

        cfg = config.load()
    except Exception:  # noqa: BLE001 - 读不到配置就当不需要
        return False
    mode = str(cfg.get("live_mode") or cfg.get("live_source") or "douyin")
    if mode not in (key, "both"):
        return False
    if key == "bilibili":
        try:
            return int(cfg.get("bilibili_room") or 0) > 0
        except (TypeError, ValueError):
            return False
    return bool(str(cfg.get("douyin_room_id") or "").strip())


def start_for_mode(mode: str | None = None) -> list:
    """按模式把该采的采集拉起来（已经在跑的不动）。返回拉起了哪些。"""
    started = []
    for key in CAPTURES:
        if mode is not None and mode not in (key, "both"):
            continue
        if not want(key):
            continue
        if alive(key):
            continue
        if spawn(key):
            started.append(key)
    return started


def stop_all() -> list:
    """全部停掉（控制台退出/全部关闭时用）。"""
    stopped = []
    for key in CAPTURES:
        if kill(key):
            stopped.append(key)
    return stopped


def state() -> dict:
    """进程状态与真实连接状态分开；旧 pid 的状态不能给新进程背书。"""
    result = {}
    for key in CAPTURES:
        current = status(key)
        process_alive = alive(key)
        stale = hung(key)
        same_process = bool(_read_pid(key)) and int(current.get("pid") or 0) == _read_pid(key)
        connected = bool(process_alive and same_process and current.get("alive")
                         and current.get("connected") and not stale)
        if connected:
            phase = "connected"
        elif not process_alive:
            phase = "stopped"
        elif stale:
            phase = "hung"
        else:
            phase = str(current.get("phase") or "starting")
        result[key] = {"alive": process_alive, "hung": stale, "status": current,
                       "want": want(key), "connected": connected, "phase": phase,
                       "last_error": str(current.get("last_error") or ""),
                       "last_event_at": float(current.get("last_event_at") or 0.0),
                       "last_open_at": float(current.get("last_open_at") or 0.0),
                       "cookie_fields": int(current.get("cookie_fields") or 0)}
    return result


def wait_connected(key: str, timeout: float = 25.0) -> bool:
    deadline = time.time() + max(0.0, float(timeout))
    while time.time() < deadline:
        current = state()[key]
        if current["connected"]:
            return True
        if not current["alive"]:
            return False
        time.sleep(0.5)
    return bool(state()[key]["connected"])
