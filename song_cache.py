"""歌曲音频缓存：预取下一首时把音频落盘，播放时优先用本地文件。

为什么要落盘：
- 现在播放直接读网易云直链，起播要等网络握手，响度分析还得边下边算；
- 落盘之后「下一首」在上一首播放期间就下好，切歌只读本地文件，几乎瞬发。

淘汰策略：按总大小封顶（默认 2G），超了从最旧的开始删。
索引不单独维护，直接看目录里文件的 mtime，少一份会写坏的元数据。
"""
from __future__ import annotations

import os
import time
import urllib.parse
import urllib.request

from lib.identity import media_key

HERE = os.path.dirname(os.path.abspath(__file__))
CACHE_DIR = os.path.join(HERE, "data", "songs_netease")
#: 缓存总大小上限（MB）；超了删最旧的
LIMIT_MB = 2048
#: 小于这个大小的文件当下载失败（有些接口会回一个空的 200）
MIN_BYTES = 64 * 1024

try:
    from logger import get_logger

    log = get_logger("songcache")
except Exception:  # noqa: BLE001 - 独立跑测试时没有日志模块
    import logging

    log = logging.getLogger("songcache")


def key_for(song_id: str = "", song: str = "", platform: str = "", artist: str = "") -> str:
    """真实 ID 优先；未知身份使用隔离的 unresolved 文件名，不能覆盖正式缓存。"""
    plat = (platform or "netease").strip().lower() or "netease"
    return media_key(plat, str(song_id or "").strip(), song, artist).replace(":", "-")


def path_for(key: str, ext: str = ".mp3") -> str:
    return os.path.join(CACHE_DIR, f"{key}{ext}")


def has(key: str) -> bool:
    path = path_for(key)
    try:
        return os.path.getsize(path) >= MIN_BYTES
    except OSError:
        return False


def get(key: str) -> str:
    """有缓存就返回路径，否则空串。"""
    return path_for(key) if has(key) else ""


def ensure(url: str, key: str, timeout: float = 20.0) -> str:
    """确保这首有本地文件；返回路径，失败返回空串（调用方退回直链）。"""
    if not url or not key:
        return ""
    if has(key):
        return path_for(key)
    os.makedirs(CACHE_DIR, exist_ok=True)
    target = path_for(key)
    temp = target + ".part"
    try:
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(request, timeout=timeout) as response, \
                open(temp, "wb") as handle:
            while True:
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                handle.write(chunk)
        if os.path.getsize(temp) < MIN_BYTES:
            os.unlink(temp)
            return ""
        os.replace(temp, target)
        prune()
        return target
    except Exception as error:  # noqa: BLE001 - 下载失败只记日志，播放走直链
        log.warning("缓存下载失败 %s：%s", key, str(error)[:80])
        try:
            os.unlink(temp)
        except OSError:
            pass
        return ""


def stats() -> dict:
    total = 0
    count = 0
    try:
        for name in os.listdir(CACHE_DIR):
            if not name.endswith(".mp3"):
                continue
            try:
                total += os.path.getsize(os.path.join(CACHE_DIR, name))
                count += 1
            except OSError:
                continue
    except OSError:
        return {"count": 0, "mb": 0.0}
    return {"count": count, "mb": round(total / 1048576, 1)}


def prune(limit_mb: int = LIMIT_MB) -> None:
    """超过上限就从最旧的开始删。"""
    try:
        files = [os.path.join(CACHE_DIR, name) for name in os.listdir(CACHE_DIR)
                 if name.endswith(".mp3")]
    except OSError:
        return
    sized = []
    for path in files:
        try:
            sized.append((os.path.getmtime(path), os.path.getsize(path), path))
        except OSError:
            continue
    total = sum(size for _, size, _ in sized)
    limit = max(64, int(limit_mb)) * 1048576
    for _, size, path in sorted(sized):
        if total <= limit:
            break
        try:
            os.unlink(path)
            total -= size
            log.info("缓存超限，删掉 %s（%.1fMB）", os.path.basename(path), size / 1048576)
        except OSError:
            continue


def touch(key: str) -> None:
    """播放命中缓存时更新 mtime，避免刚播过的歌被当成「最旧」删掉。"""
    try:
        os.utime(path_for(key), None)
    except OSError:
        pass


def source_of(url: str) -> str:
    """从直链大致认出平台，只用于缓存键前缀。"""
    host = urllib.parse.urlparse(str(url or "")).netloc.lower()
    if "kugou" in host:
        return "kugou"
    return "netease"


def now() -> float:
    return time.time()
