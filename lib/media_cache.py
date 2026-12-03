"""媒体缓存清理：歌曲和封面缓存超过 1G 就按最久没用的顺序删到 900M 以下。

从 queue_svc.py 拆出来，逻辑不变；queue_svc 仍从这里导入同名函数，调用方不用改。
"""
from __future__ import annotations

import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT) if ROOT not in sys.path else None

from logger import get_logger

log = get_logger("media_cache")

CACHE_DIRS = [os.path.join(ROOT, "data", name)
              for name in ("songs", "songs_netease", "songs_plugin", "covers")]
SONG_DIRS = tuple(os.path.join(ROOT, "data", name)
                  for name in ("songs", "songs_netease", "songs_plugin"))
COVER_DIRS = (os.path.join(ROOT, "data", "songs_chorus"),)
# 默认值：设置里没填时按 300MB 算（用户可在「语音识别与缓存」里改）
DEFAULT_LIMIT_MB = 300

#: data/tmp 是全局临时目录（lib/apppaths.py 把 tempfile 指到这里，避免写 C 盘）。
#: RVC 分离出来的 vocal_cut_*.wav 每个 8MB，2026-11-09 实测攒了 268 个 / 915MB，从没人清。
TMP_DIR = os.path.join(ROOT, "data", "tmp")
TMP_MAX_AGE = 24 * 3600


def cleanup_tmp() -> None:
    """删 data/tmp 下超过一天的文件；正在被占用的删不掉就跳过。"""
    if not os.path.isdir(TMP_DIR):
        return
    now = time.time()
    cleared = 0
    freed = 0
    for root, _dirs, files in os.walk(TMP_DIR):
        for name in files:
            full = os.path.join(root, name)
            try:
                stat = os.stat(full)
            except OSError:
                continue
            if now - stat.st_mtime < TMP_MAX_AGE:
                continue
            try:
                os.remove(full)
                cleared += 1
                freed += stat.st_size
            except OSError as error:
                log.debug(f"临时文件删不掉（可能正在用）：{error}")
    if cleared:
        log.info(f"临时目录清理：删了 {cleared} 个文件，释放 {freed / 1024 / 1024:.0f} MB")


def _limits() -> tuple:
    """缓存上限从设置读：voice.cache_limit_mb（MB）。

    0 表示不留缓存（每次清理都清空）；删到上限的八成停手，避免刚删完又长满。
    """
    try:
        from lib import settings

        mb = int(settings.get("voice.cache_limit_mb") or DEFAULT_LIMIT_MB)
    except Exception:  # noqa: BLE001 - 设置读不到就用默认
        mb = DEFAULT_LIMIT_MB
    mb = max(0, mb)
    limit = mb * 1024 * 1024
    return limit, int(limit * 0.8)


def _cache_size() -> float:
    total = 0.0
    for folder in CACHE_DIRS:
        if not os.path.isdir(folder):
            continue
        for root, _dirs, files in os.walk(folder):
            for name in files:
                try:
                    total += os.path.getsize(os.path.join(root, name))
                except OSError:
                    pass
    return total


def cleanup_cache() -> None:
    """缓存超过设置里的上限就按最久没用的顺序删到八成为止。"""
    try:
        limit, target = _limits()
        size = _cache_size()
        if size <= limit:
            return
        entries = []
        for folder in CACHE_DIRS:
            if not os.path.isdir(folder):
                continue
            for root, _dirs, files in os.walk(folder):
                for name in files:
                    full = os.path.join(root, name)
                    try:
                        stat = os.stat(full)
                    except OSError:
                        continue
                    entries.append((stat.st_atime, stat.st_size, full))
        entries.sort()
        cleared = 0
        for _atime, length, full in entries:
            if size <= target:
                break
            try:
                os.remove(full)
                size -= length
                cleared += 1
            except OSError:
                pass
        log.info(f"缓存清理：删了 {cleared} 个文件，剩余 {size / 1024 / 1024:.0f} MB")
    except Exception as error:  # noqa: BLE001 - 清理失败只记一条，不打断播放
        log.warning(f"缓存清理失败：{error}")


def cache_watch() -> None:
    cleanup_tmp()          # 启动先清一轮，别等一小时
    rounds = 0
    while True:
        time.sleep(300)
        cleanup_cache()
        rounds += 1
        if rounds % 12 == 0:   # 之后每小时清一次 tmp
            cleanup_tmp()


def _dirs_for(kind: str) -> tuple:
    if kind == "songs":
        return SONG_DIRS
    if kind == "covers":
        return COVER_DIRS
    raise ValueError(f"未知缓存类型：{kind}")


def _folder_stats(folder: str) -> dict:
    count = 0
    total = 0
    for root, _dirs, files in os.walk(folder):
        for name in files:
            try:
                size = os.path.getsize(os.path.join(root, name))
            except OSError:
                continue
            count += 1
            total += size
    return {"count": count, "bytes": total, "mb": round(total / 1048576, 2)}


def stats() -> dict:
    result = {}
    for kind in ("songs", "covers"):
        folders = [_folder_stats(folder) for folder in _dirs_for(kind) if os.path.isdir(folder)]
        result[kind] = {"count": sum(item["count"] for item in folders),
                        "bytes": sum(item["bytes"] for item in folders),
                        "mb": round(sum(item["bytes"] for item in folders) / 1048576, 2)}
    return result


def clear_cache(kind: str) -> dict:
    cleared = 0
    freed = 0
    errors = []
    for folder in _dirs_for(kind):
        for root, _dirs, files in os.walk(folder):
            for name in files:
                full = os.path.join(root, name)
                try:
                    size = os.path.getsize(full)
                    os.unlink(full)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    errors.append(str(error)[:160])
                    continue
                cleared += 1
                freed += size
    if cleared or errors:
        log.info("手动清理缓存 %s：删除 %d 个文件，释放 %d 字节，失败 %d 个",
                 kind, cleared, freed, len(errors))
    return {"kind": kind, "cleared": cleared, "freed_bytes": freed,
            "failed": len(errors), "errors": errors[:3]}
