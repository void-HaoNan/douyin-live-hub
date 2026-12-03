"""中台播放相关接口：/state /progress /history /now /art /song/request /pause /resume /skip 等。

P7 拆分产物（第 7 步）：原来都在 hub.py 里。共享状态从 hub_state 取。
"""
from __future__ import annotations

import asyncio
import json
import time

from aiohttp import web

import media_watch as media
import queue_svc as queue
import song_bridge
from hub_state import log, record_error


async def handle_state(request):
    # current_item() 自己会拿锁，这里不能套在 _lock 里调（普通 Lock 会自锁死）
    current = queue.current_item()
    with queue._lock:
        payload = {"current": current, "queue": list(queue._queue),
                   "paused": queue.is_paused()}
    with queue._prepared_lock:
        payload["preparing"] = dict(queue._preparing)
    # 直链解析失败/跳过这类提示，面板轮询带走，别再只写日志（2026-11-11 用户反馈「以为没点上」）
    payload["notice"] = queue.public_notice()
    return web.json_response(payload)


async def handle_progress(request):
    return web.json_response({"ok": True, "elapsed": round(queue.elapsed_seconds(), 1),
                              "duration": round(queue._play_duration, 1),
                              "paused": queue.is_paused()})


async def handle_history(request):
    return web.json_response({"ok": True, "items": queue._load_history()})


async def handle_snapshot(request):
    """一次拿全：state + now + 播放器开关。

    界面分别请求 /state 和 /now 时，正好卡在换歌那一瞬间会看到「一头旧一头新」。
    这里在同一个瞬间取一次，界面只认这一个包（2026-11-08 验收要求）。
    """
    # paused 优先：以前 paused=true 时 playing 仍可能是 true，界面显示「播放中」却没声
    paused = queue.is_paused()
    playing = bool(queue.player_playing()) and not paused
    item = queue.player_item() or queue.current_item() or {}
    with queue._lock:
        state = {"current": dict(item) if item else None,
                 "queue": list(queue._queue),
                 "paused": paused}
    with queue._prepared_lock:
        state["preparing"] = dict(queue._preparing)
    state["notice"] = queue.public_notice()
    playing = bool(playing) and not paused
    now = {
        "song": str(item.get("song") or ""),
        "artist": str(item.get("artist") or ""),
        "playing": bool(playing),
        "paused": paused,
        "id": str(item.get("song_id") or song_bridge.resolved_id(str(item.get("song") or "")) or ""),
        "source": str(item.get("source") or ""),
        "updated": time.time(),
    }
    return web.json_response({"state": state, "now": now,
                              "player": {"playing": bool(playing),
                                         "paused": paused}})


async def handle_now(request):
    # 以中台自己的播放状态为准：media_watch 盯的是网易云客户端窗口，
    # 跟我们用 ffplay 放的不是一回事，两边混用会出现「音乐在响、/now 说没播」。
    # 不在播的时候也要说清楚「现在挂着哪首、是不是暂停」，别让界面和 /state 打架。
    # paused 优先：以前 paused=true 时 playing 仍可能是 true，界面显示「播放中」却没声
    paused = queue.is_paused()
    playing = bool(queue.player_playing()) and not paused
    item = queue.player_item() or queue.current_item() or {}
    if item.get("song"):
        artist = str(item.get("artist") or "")
        return web.json_response({
            "title": (f"{item['song']} - {artist}" if artist else str(item["song"])),
            "song": str(item["song"]),
            "artist": artist,
            "playing": bool(playing),
            "paused": paused,
            "updated": time.time(),
            "id": str(item.get("song_id") or song_bridge.resolved_id(str(item.get("song") or "")) or ""),
            "source": str(item.get("source") or ""),
        })
    state = dict(media._state)
    if not state.get("song"):
        # 没在播也把「上次听到哪首」显示出来，卡片不留空白（用户要求：启动只加载不播放）
        try:
            import ambient

            state.update(ambient.display_now())
        except Exception:  # noqa: BLE001, S110 - 背景歌单没起来就不补
            pass
    state["playing"] = False
    state["paused"] = paused
    return web.json_response(state)


def _art_stale(queue_item_id: str) -> bool:
    if not queue_item_id:
        return False
    current = queue.current_item() or {}
    return str(current.get("queue_item_id") or "") != queue_item_id


async def handle_art(request):
    # 取封面歌词要联网，丢线程池，别把事件循环卡住（卡住时状态轮询全停，界面就卡）
    import asyncio

    song_id = (request.query.get("id") or "").strip()
    query = request.query.get("q", "")
    platform = (request.query.get("platform") or "").strip()
    artist = (request.query.get("artist") or "").strip()
    # 跨平台音源的真实 ID 独立传；id 只留给网易云，不能拿来冒充 QQ/酷我的 ID。
    media_id = (request.query.get("media_id") or "").strip()
    queue_item_id = str(request.query.get("queue_item_id") or "").strip()
    if _art_stale(queue_item_id):
        return web.json_response({"ok": False, "stale": True, "queue_item_id": queue_item_id})
    loop = asyncio.get_running_loop()
    if platform and platform != "netease" and query:
        # 音频来自酷我/QQ/酷狗：封面歌词转给翻唱插件的统一接口，中台只拿结果
        result = await loop.run_in_executor(
            None, media._art_from_plugin, query, artist, platform, media_id)
    elif song_id:
        result = await loop.run_in_executor(None, media._art_and_lyrics_by_id, song_id)
    else:
        result = await loop.run_in_executor(None, media._art_and_lyrics, query)
    if queue_item_id:
        # executor 联网期间可能已经切歌：返回前必须按当前任务再校验一次。
        if _art_stale(queue_item_id):
            return web.json_response({"ok": False, "stale": True, "queue_item_id": queue_item_id})
        result = dict(result or {}) | {"queue_item_id": queue_item_id}
    return web.json_response(result)


async def handle_song_request(request):
    """点歌、唱歌和次数查询的统一 HTTP 网关。"""
    import song_service

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 空 body 按拒绝处理
        payload = {}
    result = song_service.submit_request(payload)
    if not result.get("ok"):
        log.info("[歌曲指令] 拒绝：%s（%s）", result.get("note") or "未受理",
                 result.get("reason") or "")
        return web.json_response(result, status=400)
    return web.json_response(result)


async def handle_song_credits(request):
    import song_service
    from lib.identity import viewer_key

    platform = str(request.query.get("platform") or "douyin")
    uid = str(request.query.get("uid") or "")
    key = str(request.query.get("viewer_key") or "") or viewer_key(platform, uid)
    balance = song_service.default_service().ledger.balance(key)
    return web.json_response({"ok": True, "viewer_key": key, "balance": balance,
                              "note": f"剩余 {balance['available']} 次，另有 {balance['reserved']} 次正在排队"})


async def handle_replay(request):
    payload = await request.json(loads=json.loads)
    song = str(payload.get("song") or "")
    loop = asyncio.get_running_loop()
    # 回放要下歌，不能堵住接口，丢到线程池后台跑
    loop.run_in_executor(None, queue.replay_song, song)
    return web.json_response({"ok": True, "song": song, "async": True})


async def handle_pause(request):
    ok = queue.set_paused(True)
    # 暂停会把播放器挂起，队列线程就卡在当前这首上，后面的歌全排队：
    # 2026-11-01 没人记得点过暂停，十首歌等了几个小时。日志必须留下这一笔。
    log.info(f"播放已暂停（待播 {len(queue._queue)} 首）")
    return web.json_response({"ok": ok})


async def handle_playback_stop(request):
    """退出程序时用：直接停掉当前播放（杀掉 ffplay），但不留「暂停」状态。"""
    try:
        queue.stop_playback()
        log.info("退出前已停止播放")
        return web.json_response({"ok": True})
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
        record_error("停止播放", error)
        return web.json_response({"ok": False, "error": str(error)[:80]})


async def handle_resume(request):
    ok = queue.set_paused(False)
    # 退出程序时控制台会把背景歌单一起暂停（/ambient/pause?from_exit=true）。
    # 1.5.31 起启动不再自动恢复它，所以用户点播放时这里要把它拉回来，
    # 否则只放一首就断，看着像「顺序播放坏了」（2026-11-13 现场）。
    try:
        import ambient

        if ambient.resume_after_exit():
            log.info("背景歌单跟着播放键恢复（上次是退出时暂停的）")
    except Exception as error:  # noqa: BLE001 - 背景歌单拉不起来不该挡住播放
        record_error("恢复背景歌单", error)
    log.info("播放已恢复")
    return web.json_response({"ok": ok})


async def handle_queue_clear(request):
    """清空待播队列（不动正在播的那首）。"""
    with queue._lock:
        removed_items = list(queue._queue)
        removed = len(removed_items)
        for item in removed_items:
            if item.get("queue_item_id"):
                queue.ledger().release(str(item["queue_item_id"]), "queue-clear")
        queue._queue.clear()
    queue.save_state()
    return web.json_response({"ok": True, "removed": removed})


async def handle_skip(request):
    # prev=true 是「上一首」在用：同样要停当前，但不能让背景歌单顺手补一首新的，
    # 否则它和随后回放的上一首抢播放（2026-11-08 验收发现）
    prev = False
    try:
        payload = await request.json(loads=json.loads)
        prev = bool((payload or {}).get("prev"))
    except Exception:  # noqa: BLE001 - 没传 body 就按普通「下一首」处理
        prev = False
    ok = queue.skip_current(advance_ambient=not prev)
    if not prev:
        # 背景歌单的歌不在队列里：跳过之后必须有人立刻把它「现在该放的那首」排上，
        # 否则要等看护线程醒来（实测 5 秒以上全是静音，用户看到的是「卡住」）。
        # 解析直链要联网，所以丢线程里跑，别卡住事件循环。
        def _fill() -> None:
            try:
                import ambient

                if not ambient.STATE.get("enabled"):
                    return
                pick = ambient.current_pick()
                if pick:
                    queue.play_now(pick.get("name") or "", pick.get("id") or "")
                    log.info("[下一首] 立刻起播：%s", str(pick.get("name") or "")[:24])
            except Exception as error:  # noqa: BLE001 - 排不上还有看护线程兜底
                record_error("切歌后起播", error)

        asyncio.get_running_loop().run_in_executor(None, _fill)
    return web.json_response({"ok": ok})


async def handle_previous(request):
    """上一首：从中台自己的历史里挑，绕开「跳过」和背景歌单的抢歌问题。

    解析音源要联网，可能十几秒：这里立刻返回，真正切歌放后台做，
    不把控制台的请求卡住（2026-11-08 实测 20 秒超时）。
    """
    loop = asyncio.get_running_loop()
    loop.run_in_executor(None, queue.play_previous)
    return web.json_response({"ok": True, "async": True})


async def handle_cache_stats(request):
    from lib import media_cache

    result = await asyncio.to_thread(media_cache.stats)
    return web.json_response({"ok": True, **result})


async def handle_cache_clear(request):
    from lib import media_cache

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001
        payload = {}
    kind = str(payload.get("kind") or "")
    if kind not in ("songs", "covers"):
        return web.json_response({"ok": False, "error": "未知缓存类型"}, status=400)
    with queue._prepared_lock:
        preparing = bool(queue._preparing.get("song"))
    if queue.player_playing() or preparing:
        return web.json_response({"ok": False, "busy": True,
                                  "error": "正在播放或准备翻唱，请先暂停后再清理缓存"}, status=409)
    try:
        result = await asyncio.to_thread(media_cache.clear_cache, kind)
    except OSError as error:
        return web.json_response({"ok": False, "error": str(error)[:160]}, status=500)
    result["ok"] = not result["failed"]
    if result["failed"]:
        result["error"] = "部分文件删除失败：" + "；".join(result["errors"])
    return web.json_response(result)


async def handle_privilege(request):
    """查某人的点歌优先级：舰长/星守护/粉丝团各加多少分。"""
    platform = str(request.query.get("platform") or "douyin").strip()
    user = str(request.query.get("user") or "").strip()
    try:
        import privilege
        return web.json_response({"ok": True, **privilege.priority_of(platform, user)})
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
        return web.json_response({"ok": False, "error": str(error)[:80],
                                  "priority": 100, "bonus": 0, "label": ""})


