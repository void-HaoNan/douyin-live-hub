"""聊天活动：谁在说话，以及「用户安静了多久」。

为什么要单独一份：对话流水里既有主播/观众（用户），也有大肥鱼（助手）和系统通知。
主动聊天和空闲气泡只允许用户行推进静默——AI 回复、系统提示不能把自己刚说的话
当成「有人说话了」，否则越说越不会停。

优先级：
1. 新记录的 ``activity`` 字段（user / assistant / system）为准；
2. 旧记录没有这个字段，按已知 role 映射：大肥鱼/肥鱼 → assistant，系统 → system，
   主播/观众 → user；旧日志里观众一栏直接写昵称，其它非空 role 也按 user 处理；
3. 两边都没有 → None（坏行/空行，不参与计时）。

只读文件末尾，不整读；当前日志没有用户行时回退到 ``chat_log.jsonl.old``。
坏行、坏时间、非对象 JSON 一律跳过，绝不让计时器崩掉。
"""
from __future__ import annotations

import json
import math
import os
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_LOG = os.path.join(ROOT, "data", "chat_log.jsonl")
OLD_SUFFIX = ".old"

USER = "user"
ASSISTANT = "assistant"
SYSTEM = "system"

TAIL_LINES = 1000
TAIL_BYTES = 128 * 1024

_ASSISTANT_ROLES = {"大肥鱼", "肥鱼"}
_ASSISTANT_NAMES = {"assistant", "ai", "bot"}
_SYSTEM_ROLES = {"系统"}
_SYSTEM_NAMES = {"system"}
_USER_ROLES = {"主播", "观众", "用户", "viewer"}


def classify(item: dict) -> str | None:
    """一条聊天记录属于谁：activity 优先，旧 role 按已知角色映射。"""
    activity = str(item.get("activity") or "").strip().lower()
    if activity in (USER, ASSISTANT, SYSTEM):
        return activity

    role = str(item.get("role") or "").strip()
    if not role:
        return None
    name = role.lower()
    if role in _ASSISTANT_ROLES or name in _ASSISTANT_NAMES:
        return ASSISTANT
    if role in _SYSTEM_ROLES or name in _SYSTEM_NAMES:
        return SYSTEM
    if role in _USER_ROLES or name in _USER_ROLES:
        return USER
    # 2026-11-17 之前的观众行把昵称直接写在 role 里，没有别的标记。
    return USER


def _tail_lines(path: str, limit: int = TAIL_LINES, max_bytes: int = TAIL_BYTES) -> list[str]:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - max_bytes))
            blob = handle.read().decode("utf-8", "ignore")
    except OSError:
        return []
    return [line.strip().lstrip("\ufeff") for line in blob.splitlines()[-limit:] if line.strip()]


def _parse(line: str) -> dict | None:
    if not line.startswith("{"):
        return None
    try:
        item = json.loads(line)
    except (json.JSONDecodeError, ValueError):
        return None
    if not isinstance(item, dict):
        return None
    try:
        ts = float(item.get("ts") or 0)
    except (TypeError, ValueError):
        return None
    if ts <= 0 or not math.isfinite(ts):
        return None
    activity = classify(item)
    if not activity:
        return None
    return {
        "ts": ts,
        "activity": activity,
        "role": str(item.get("role") or "").strip(),
        "text": str(item.get("text") or "").strip(),
        "channel": str(item.get("channel") or ""),
        "platform": str(item.get("platform") or ""),
    }


def _read(path: str, limit: int = TAIL_LINES) -> list[dict]:
    rows = []
    for line in _tail_lines(path, limit):
        row = _parse(line)
        if row is not None:
            rows.append(row)
    return rows


def rows(path: str = DEFAULT_LOG, limit: int | None = None,
         window: float | None = None, now: float | None = None) -> list[dict]:
    """聊天记录（已归一 activity）；当前日志没有可用行时回退 .old。

    window 给定时只保留最近这么多秒（含边界），limit 取最后 N 条。
    """
    data = [row for row in _read(path) if row["text"]]
    if not data:
        data = [row for row in _read(path + OLD_SUFFIX) if row["text"]]
    if window is not None:
        now = time.time() if now is None else float(now)
        data = [row for row in data if 0.0 <= now - row["ts"] <= window]
    if limit is not None:
        count = max(0, int(limit))
        data = data[-count:] if count else []
    return data


def last_user_ts(path: str = DEFAULT_LOG) -> float | None:
    """最后一条用户行的时间；当前日志没有用户行时回退 .old。没有记录返回 None。"""
    for candidate in (path, path + OLD_SUFFIX):
        stamps = [row["ts"] for row in _read(candidate) if row["activity"] == USER]
        if stamps:
            return max(stamps)
    return None


def silent_seconds(now: float | None = None, path: str = DEFAULT_LOG) -> float | None:
    """用户已经安静了多少秒；从来没有用户记录时返回 None。"""
    now = time.time() if now is None else float(now)
    stamp = last_user_ts(path=path)
    if stamp is None:
        return None
    return max(0.0, now - stamp)
