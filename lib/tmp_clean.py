"""清 `data/tmp` 里的过期临时文件。

RVC / gradio 每合成一次就在 `data/tmp` 留一个中间 wav，一个几千万字节，攒一天就几百 MB。
这些文件只在生成那一刻有用，过了当天就该清。规则定死三条：

- 先按年龄删：超过 `max_age_seconds`（默认 24 小时）没动过的，直接删；
- 再按总量删：清完年龄还超过 `limit_bytes`（默认 300 MB），从最老的开始删，直到够小；
- 最近 `keep_newer_seconds`（默认 1 小时）刚写过的文件一律不删——可能正在被合成进程读。

`fastembed_cache` 这类模型缓存不进清理范围：删了要重新下 90 MB，那是用户等不起的。
只删文件不删目录；删不掉（被服务占用）就跳过，下次启动再清。
"""

from __future__ import annotations

import os
import time

#: 多久没动过就算过期
MAX_AGE_SECONDS = 24 * 60 * 60
#: 清完年龄之后 tmp 允许留多大（中间 wav 生成完就没用，卡 200 MB 够跑一次长合成）
LIMIT_BYTES = 200 * 1024 * 1024
#: 这么新的文件不碰，可能在用
KEEP_NEWER_SECONDS = 60 * 60
#: 这些子目录是花钱下下来的缓存，不动
KEEP_NAMES = ("fastembed_cache",)


def _scan(tmp_dir: str, keep_names: tuple[str, ...]) -> list[tuple[float, int, str]]:
    """列出 tmp 下所有文件，返回 (mtime, size, path)；跳过 keep_names 子目录。"""
    entries: list[tuple[float, int, str]] = []
    for root, dirs, files in os.walk(tmp_dir):
        dirs[:] = [name for name in dirs if name not in keep_names]
        for name in files:
            path = os.path.join(root, name)
            try:
                info = os.stat(path)
            except OSError:
                continue
            entries.append((info.st_mtime, info.st_size, path))
    return entries


def _remove(entries: list[tuple[float, int, str]]) -> tuple[int, int]:
    removed = 0
    freed = 0
    for _mtime, size, path in entries:
        try:
            os.remove(path)
        except OSError:
            continue  # 正被占用：留给下次启动
        removed += 1
        freed += size
    return removed, freed


def clean(
    tmp_dir: str,
    max_age_seconds: float = MAX_AGE_SECONDS,
    limit_bytes: int = LIMIT_BYTES,
    keep_newer_seconds: float = KEEP_NEWER_SECONDS,
    keep_names: tuple[str, ...] = KEEP_NAMES,
    now: float | None = None,
) -> tuple[int, int]:
    """清一次 tmp，返回 (删了几个, 回收多少字节)；目录不存在就返回 (0, 0)。"""
    if not tmp_dir or not os.path.isdir(tmp_dir):
        return 0, 0
    moment = time.time() if now is None else now
    entries = sorted(_scan(tmp_dir, keep_names))
    if not entries:
        return 0, 0

    age_deadline = moment - max_age_seconds
    expired = [entry for entry in entries if entry[0] < age_deadline]
    removed, freed = _remove(expired)

    remaining = [entry for entry in entries if entry[0] >= age_deadline]
    total = sum(size for _mtime, size, _path in remaining)
    fresh_deadline = moment - keep_newer_seconds
    over_cap: list[tuple[float, int, str]] = []
    for entry in remaining:  # 已按 mtime 升序，从最老的删起
        if total <= limit_bytes:
            break
        if entry[0] >= fresh_deadline:
            break
        over_cap.append(entry)
        total -= entry[1]
    more_removed, more_freed = _remove(over_cap)
    return removed + more_removed, freed + more_freed
