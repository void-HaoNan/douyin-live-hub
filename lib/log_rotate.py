"""data 下追加型大文件的滚动（events.jsonl / chat_log.jsonl）。

为什么单独一个模块：这两个文件被一堆地方盯着——hub 的补播断点、对话面板、点歌判断、
好感度、语音节奏——滚动规则只能有一份，不然改一处、别处还是老规矩。

滚动方式：够大了就改名成 `<文件>.old`，只留一份旧文件，不删内容。
读方全是「用的时候才 open、读完就关」，所以改名不会卡住它们；万一那一刻真被人开着
（Windows 开着句柄不许改名），这一轮就当没发生、下次再滚，绝不为了腾地方丢写入。
"""

from __future__ import annotations

import os

LIMIT = 5 * 1024 * 1024
SUFFIX = ".old"


def rotate(path: str, limit: int = LIMIT, suffix: str = SUFFIX) -> int:
    """超过 limit 就把文件滚成 <path><suffix>，返回滚掉时的字节数；没滚返回 0。"""
    try:
        size = os.path.getsize(path)
    except OSError:
        return 0
    if size < limit:
        return 0
    try:
        os.replace(path, path + suffix)
    except OSError:
        # 有进程开着这个文件（Windows 不允许改名）：这次放手，下一轮再试。
        return 0
    return size


def rotate_all(paths, limit: int = LIMIT) -> list[tuple[str, int]]:
    """逐个滚，返回真正滚过的 [(路径, 字节数)]。"""
    done = []
    for path in paths:
        size = rotate(path, limit)
        if size:
            done.append((path, size))
    return done
