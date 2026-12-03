"""文本/日志小工具：读追加写日志的末尾几行。

events.jsonl / chat_log.jsonl 都是几 MB 甚至几十 MB 的追加文件，不能整读；
这里只读末尾 64KB 再切行。以前 viewer_engage 和 viewer_activity 各写了一份。
"""
from __future__ import annotations

import json
import os


def tail_lines(path: str, limit: int = 200, window: int = 64 * 1024) -> list[str]:
    """返回文件末尾最多 limit 行（已 strip、跳过空行）；读不到就返回空列表。"""
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - window))
            blob = handle.read().decode("utf-8", "ignore")
    except OSError:
        return []
    return [line.strip() for line in blob.splitlines()[-limit:] if line.strip()]


def tail_json(path: str, limit: int = 200, window: int = 64 * 1024) -> list[dict]:
    """读追加写 jsonl 的末尾若干条：解析成 dict，坏行跳过。"""
    rows = []
    for line in tail_lines(path, limit, window):
        try:
            item = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(item, dict):
            rows.append(item)
    return rows
