"""每轮回复的逐段耗时：写 turn_trace.jsonl，并按天给出 p50/p95。

P0 的度量层（2026-11-13）：插件在「事件到达 / 首 token / 首包声音 / 播放结束」四点打时间戳，
回合结束发一行过来；这里只做存储与统计，不参与回复。文件 IO 全放线程里，不堵事件循环。
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from aiohttp import web

from hub_state import HERE, log

TRACE_FILE = os.path.join(HERE, "data", "turn_trace.jsonl")
#: 回话权：同一条消息（key = 平台|文本 的哈希）10 秒内只允许一条路回
_CLAIMS: dict = {}
CLAIM_TTL = 10.0
#: 统计口径：从「事件到达」起算的毫秒数
STAGES = ("prep_ms", "conn_ms", "token_ms", "audio_ms", "total_ms")


def _append_row(row: dict) -> None:
    os.makedirs(os.path.dirname(TRACE_FILE), exist_ok=True)
    with open(TRACE_FILE, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _read_today(start: float) -> list:
    rows = []
    try:
        with open(TRACE_FILE, "r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if float(row.get("at") or 0) >= start:
                    rows.append(row)
    except FileNotFoundError:
        pass
    return rows


def _percentile(values: list, q: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, round(q * (len(ordered) - 1))))
    return round(ordered[index], 1)


async def handle_turn_claim(request):
    """申请一条消息的回话权。先到先得，10 秒内重复申请返回 ok=false。

    直连和 AstrBot 两条路都在入口申请，拿不到的就放弃——不放显示层去重，
    从机制上保证「同一条消息只回一次」。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception as error:  # noqa: BLE001 - 坏请求直接拒
        return web.json_response({"ok": False, "error": str(error)[:80]}, status=400)
    key = str(payload.get("key") or "").strip()
    if not key:
        return web.json_response({"ok": False, "error": "missing key"}, status=400)
    now = time.time()
    for stale in [item for item, at in _CLAIMS.items() if now - at > CLAIM_TTL]:
        _CLAIMS.pop(stale, None)
    if key in _CLAIMS:
        return web.json_response({"ok": False, "owner": "already",
                                  "age": round(now - _CLAIMS[key], 2)})
    _CLAIMS[key] = now
    return web.json_response({"ok": True})


async def handle_turn_trace(request):
    """插件回合结束上报一行：{source, channel, t_event, token_ms, audio_ms, total_ms}。"""
    try:
        row = await request.json(loads=json.loads)
    except Exception as error:  # noqa: BLE001 - 坏数据直接拒，不要写脏文件
        return web.json_response({"ok": False, "error": str(error)[:80]}, status=400)
    row["at"] = time.time()
    await asyncio.to_thread(_append_row, row)
    return web.json_response({"ok": True})


async def handle_turns_today(request):
    """今天的逐段 p50/p95。查不到数据就返回 count=0，不报错。"""
    day = time.strftime("%Y-%m-%d")
    start = time.mktime(time.strptime(day, "%Y-%m-%d"))
    rows = await asyncio.to_thread(_read_today, start)
    metrics = {}
    for key in STAGES:
        values = [float(row.get(key) or 0) for row in rows if float(row.get(key) or 0) > 0]
        metrics[key] = {"count": len(values), "p50": _percentile(values, 0.5),
                        "p95": _percentile(values, 0.95),
                        "max": round(max(values), 1) if values else 0.0}
    by_source = {}
    for row in rows:
        name = str(row.get("source") or "?")
        by_source[name] = by_source.get(name, 0) + 1
    if rows:
        log.info("[度量] 今日 %d 轮：首 token p50=%.0fms p95=%.0fms，首包 p50=%.0fms，全程 p50=%.0fms",
                 len(rows), metrics["token_ms"]["p50"], metrics["token_ms"]["p95"],
                 metrics["audio_ms"]["p50"], metrics["total_ms"]["p50"])
    return web.json_response({"ok": True, "day": day, "count": len(rows),
                              "by_source": by_source, "metrics": metrics})
