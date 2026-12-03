"""中台的直播源接口：开播、查当前源、切换抖音/B站。

P7 拆分产物（第 7 步）：原来都在 hub.py 里。采集线程对象放在 hub_state，
这里一律用 `state.XXX` 读（会被重新赋值，不能 from ... import 拿旧引用）。
"""
from __future__ import annotations

import asyncio
import json

from aiohttp import web

import config
import hub_state as state
from hub_state import log


def _source_unchanged(cfg: dict, mode: str, douyin_room: str, bili_room: str) -> bool:
    """模式、两个房间号都没变就返回 True——这时不要停/起采集。

    2026-11-07：控制台保存设置会调这个接口，老逻辑不管变没变都先停再拉起采集，
    一次白等 5 秒（拉起时每 0.5 秒探一次、最多 10 次），而且是在事件循环里同步做的，
    这 5 秒里所有接口都在排队——控制台「打开设置 3 秒」就是三个请求在排队。
    """
    current = str(cfg.get("live_mode") or cfg.get("live_source") or "douyin")
    if current != mode:
        return False
    if douyin_room and str(cfg.get("douyin_room_id") or "") != douyin_room:
        return False
    return not (bili_room and str(int(cfg.get("bilibili_room") or 0)) != bili_room)


async def handle_live_source(request):
    """查当前模式、两个房间号和各自的连接状态。"""
    cfg = config.load()
    return web.json_response({
        "ok": True,
        "mode": str(cfg.get("live_mode") or cfg.get("live_source") or "douyin"),
        "douyin_on": state._douyin_capture_alive(),
        "douyin_room": str(cfg.get("douyin_room_id") or ""),
        "bilibili_room": int(cfg.get("bilibili_room") or 0),
        "bilibili": state._bili_status(),
    })


async def handle_live_source_switch(request):
    """切换直播源。mode: douyin / bilibili / both，可同时改两个房间号。"""
    payload = await request.json(loads=json.loads)
    mode = str(payload.get("mode") or payload.get("source") or "douyin").lower()
    if mode not in ("douyin", "bilibili", "both"):
        return web.json_response({"ok": False, "error": "mode 只能是 douyin / bilibili / both"}, status=400)
    patch = {"live_mode": mode, "live_source": mode}
    douyin_room = str(payload.get("douyin_room") or "").strip()
    bili_room = str(payload.get("bilibili_room") or "").strip()
    cfg = config.load()
    if _source_unchanged(cfg, mode, douyin_room, bili_room):
        log.info("直播源没变（%s），不重启采集", mode)
        return web.json_response({"ok": True, "mode": mode, "unchanged": True,
                                  "douyin_room": str(cfg.get("douyin_room_id") or ""),
                                  "bilibili_room": int(cfg.get("bilibili_room") or 0)})
    if douyin_room:
        patch["douyin_room_id"] = douyin_room
    if bili_room:
        try:
            patch["bilibili_room"] = int(bili_room)
        except Exception:  # noqa: BLE001 - 起停采集失败要记日志/回 JSON，不能挂住请求
            return web.json_response({"ok": False, "error": "B站房间号要是数字"}, status=400)
    config.save(patch)
    cfg = config.load()
    if mode in ("bilibili", "both") and not int(cfg.get("bilibili_room") or 0):
        return web.json_response({"ok": False, "error": "B站房间号是空的"}, status=400)
    # 采集启停要几秒，扔线程池：不然这几秒里所有接口都排队（设置页打开慢就是它）
    loop = asyncio.get_running_loop()
    await loop.run_in_executor(None, state._stop_sources)
    await loop.run_in_executor(None, state._start_sources, mode)
    log.info("直播源切换到 %s", mode)
    return web.json_response({"ok": True, "mode": mode,
                              "douyin_room": str(cfg.get("douyin_room_id") or ""),
                              "bilibili_room": int(cfg.get("bilibili_room") or 0)})


