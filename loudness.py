"""歌曲响度归一化：用 ffmpeg 的 EBU R128 loudnorm 分析整体响度，播放时按分贝增益对齐。

只做数字增益，不重编码、不改采样，音质不动；增益有上下限，防止削顶或过小。
"""
from __future__ import annotations

import os
import re
import subprocess
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_FILE = os.path.join(HERE, "data", "loudness.json")
TARGET_LUFS = -16.0
MIN_GAIN_DB = -10.0
MAX_GAIN_DB = 12.0
_lock = threading.Lock()

try:
    from logger import get_logger

    log = get_logger("loudness")
except Exception:  # noqa: BLE001 - 独立跑测试时没有日志模块
    import logging

    log = logging.getLogger("loudness")


def _load() -> dict:
    from lib import jsonio

    data = jsonio.read_json(CACHE_FILE)
    return data if isinstance(data, dict) else {}


def _save(data: dict) -> None:
    from lib import jsonio

    jsonio.write_json(CACHE_FILE, data)


def measure(path: str):
    """返回整首歌的 integrated LUFS，失败返回 None。"""
    if not path:
        return None
    # 只分析前 120 秒，够估整体响度，又不至于让第一首等太久
    command = ["ffmpeg", "-hide_banner", "-nostats", "-t", "120", "-i", str(path),
               "-af", "loudnorm=print_format=json", "-f", "null", "-"]
    try:
        # 必须指定 utf-8：默认按系统编码（中文 Windows 是 GBK）解码 ffmpeg 输出，
        # 遇到中文歌名/路径就抛 UnicodeDecodeError，读线程直接崩（实装日志 16 次，2026-11-11）
        proc = subprocess.run(command, capture_output=True, text=True, timeout=120,
                              encoding="utf-8", errors="replace",
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except Exception:
        return None
    match = re.search(r'"input_i"\s*:\s*"(-?[\d.]+)"', proc.stderr or "")
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def warm(path: str, key: str = "") -> None:
    """后台把这首歌的响度算好存缓存，播放时就不用等（线程，失败只记日志）。

    2026-11-08 实测：在线直链要 ffmpeg 边下边分析，一首歌 2~3 秒，
    而 play() 以前是 wait=True 同步等它，起播就被拖了几秒。
    """
    if not path:
        return
    cache_key = str(key or "") or str(path)
    with _lock:
        if cache_key in _load():
            return

    def work() -> None:
        try:
            gain_for(path, cache_key, wait=True)
        except Exception as error:  # noqa: BLE001 - 后台预分析失败不影响播放
            log.warning("响度预分析失败：%s", str(error)[:60])

    threading.Thread(target=work, daemon=True).start()


def gain_for(path: str, key: str = "", wait: bool = True):
    """这首歌该加多少 dB；结果按 key（歌 id）缓存。wait=False 且没缓存时返回 None，交给后台分析。"""
    if not path:
        return 0.0
    cache_key = str(key or "") or str(path)
    with _lock:
        cached = _load()
        if cache_key in cached:
            try:
                return float(cached[cache_key].get("gain", 0.0))
            except Exception:
                return 0.0
    if not wait:
        return None
    lufs = measure(path)
    if lufs is None or lufs <= -70.0:
        return 0.0
    gain = max(MIN_GAIN_DB, min(MAX_GAIN_DB, TARGET_LUFS - lufs))
    with _lock:
        cached = _load()
        cached[cache_key] = {"gain": round(gain, 2), "lufs": round(lufs, 1), "at": time.time()}
        if len(cached) > 3000:
            cached = dict(sorted(cached.items(), key=lambda kv: kv[1].get("at", 0))[-2000:])
        _save(cached)
    return gain


