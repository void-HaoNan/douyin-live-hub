"""歌词取行的唯一实现：控制台和悬浮窗都调这里，别再各写一套。

以前的毛病：
- 控制台在「这句还没到」时显示占位提示，悬浮窗却直接给第一句；
- 两边各自实现一遍「往下找最后一个时间戳」，改一处另一个人不知道。
现在统一成：没到第一句就返回空串（谁显示占位由调用方决定），到了就返回那一句。
"""
from __future__ import annotations


def normalize(lines) -> list[tuple[float, str]]:
    """把 [[秒, 文本], ...] 收成 [(秒, 文本)]，坏数据直接丢掉。"""
    out: list[tuple[float, str]] = []
    for item in lines or []:
        if isinstance(item, (list, tuple)) and len(item) >= 2:
            try:
                out.append((float(item[0]), str(item[1])))
            except (TypeError, ValueError):
                continue
    return out


def index_at(lines, seconds: float) -> int:
    """当前应该显示第几行；还没到第一句返回 -1。"""
    rows = normalize(lines) if lines and not isinstance(lines[0], (tuple, list)) else lines
    rows = lines or []
    found = -1
    for position, row in enumerate(rows):
        try:
            stamp = float(row[0])
        except (TypeError, ValueError, IndexError):
            continue
        if stamp <= seconds:
            found = position
        else:
            break
    return found


def current(lines, seconds: float) -> tuple[str, float | None]:
    """返回 (当前歌词, 该行时间戳)；没到第一句返回 ("", None)。"""
    rows = lines or []
    index = index_at(rows, seconds)
    if index < 0:
        return "", None
    row = rows[index]
    try:
        stamp = float(row[0])
        text = str(row[1])
    except (TypeError, ValueError, IndexError):
        return "", None
    return text, stamp


def translation(trans, stamp: float | None) -> str:
    """按整秒找译文；trans 支持 {秒: 文本} 或 [[秒, 文本], ...]。"""
    if stamp is None:
        return ""
    key = int(float(stamp))
    if isinstance(trans, dict):
        return str(trans.get(key) or trans.get(stamp) or "")
    for row in trans or []:
        try:
            if int(float(row[0])) == key:
                return str(row[1])
        except (TypeError, ValueError, IndexError):
            continue
    return ""


def pair(lines, trans, seconds: float) -> tuple[str, str, float | None]:
    """一次拿到 (原文, 译文, 时间戳)，控制台和悬浮窗都用它。"""
    text, stamp = current(lines, seconds)
    return text, translation(trans, stamp), stamp
