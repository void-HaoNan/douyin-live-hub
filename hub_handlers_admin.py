"""中台的管理接口：/health、/services、/service/restart、/ws。

P7 拆分产物（第 7 步）：原来都在 hub.py 里。
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from aiohttp import WSMsgType, web

import hub_state
import mic_listen
import queue_svc as queue
import watchdog as service_watchdog
from hub_state import (
    LAST_ERROR,
    LAST_EVENT,
    MIC_ENABLED,
    MIC_STATE,
    PENDING_EVENTS,
    TTS_ACTIVE,
    clients,
    log,
    mic_busy,
    setting_bool,
)


def desktop_listen_enabled() -> bool:
    """电脑声音默认关：没主动开就不听回环。"""
    return setting_bool("desktop.enabled", False)


def _service_items() -> list:
    """服务清单来自守护进程那份，状态也用它自己的判定，别再抄一遍。"""
    return [{"name": item["name"], "port": int(item.get("port") or 0),
             "running": bool(service_watchdog.is_up(item))}
            for item in service_watchdog.SERVICES]


def _delayed_restart(name: str) -> None:
    """先回包再动手：重启中台就是重启自己，不能在处理请求的线程里直接杀。"""
    item = next((one for one in service_watchdog.SERVICES if one["name"] == name), None)
    if item is None:
        return
    time.sleep(0.4)
    service_watchdog.restart(item, force=True)


async def handle_health(request):
    # 只看最近 2 分钟的错误：TTS 重启这类短时故障不该让守护一直以为服务坏了
    fresh = bool(LAST_ERROR["text"]) and (time.time() - LAST_ERROR["at"] < 120)
    return web.json_response({"ok": not fresh, "queue": bool(queue._queue),
                              "playing": bool(queue.player_playing()),
                              "clients": len(clients),
                              "last_error": LAST_ERROR["text"],
                              "last_event": round(time.time() - LAST_EVENT["at"], 1) if LAST_EVENT["at"] else None,
                              "mic_on": bool(MIC_ENABLED["on"]),
                              "mic_busy": bool(mic_busy()),
                              "tts_count": TTS_ACTIVE["count"],
                              "mic_speaking": bool(MIC_STATE["speaking"]),
                              "mic_speak_age": round(time.time() - MIC_STATE["at"], 1) if MIC_STATE["at"] else None,
                              "tts_at_age": round(time.time() - TTS_ACTIVE["at"], 1) if TTS_ACTIVE["at"] else None,
                              "mic_age": round(mic_listen.last_block_age(), 1),
                              "desktop_on": desktop_listen_enabled(),
                              "vram": queue.vram_snapshot(),
                              # 读模块属性而不是 import 时拿到的副本：
                              # STARTED 只在中台进程启动时定一次，但统一走它更好排查
                              "plugin": hub_state.plugin_status(),
                              "uptime": round(time.time() - hub_state.STARTED, 1)})


async def handle_services(request):
    loop = asyncio.get_running_loop()
    items = await loop.run_in_executor(None, _service_items)
    return web.json_response({"ok": True, "items": items})


async def handle_service_restart(request):
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 读不到就回默认值，不能把请求挂住
        payload = {}
    name = str(payload.get("name") or "").strip()
    if not any(item["name"] == name for item in service_watchdog.SERVICES):
        return web.json_response({"ok": False, "error": "没有这个服务"}, status=400)
    loop = asyncio.get_running_loop()
    loop.run_in_executor(None, _delayed_restart, name)
    return web.json_response({"ok": True, "name": name})


async def handle_ws(request):
    ws = web.WebSocketResponse(heartbeat=20)
    await ws.prepare(request)
    clients.add(ws)
    # 中台重启期间攒下的弹幕，等适配器一连上来就补播，不然那段时间的弹幕就没了
    try:
        if PENDING_EVENTS:
            backlog = list(PENDING_EVENTS)
            PENDING_EVENTS.clear()
            for line in backlog:
                await ws.send_str(line)
            log.info("补播中台重启期间的弹幕 %d 条", len(backlog))
    except Exception:  # noqa: BLE001, S110 - 读不到就回默认值，不能把请求挂住
        pass
    try:
        async for msg in ws:
            if msg.type == WSMsgType.TEXT and msg.data == "ping":
                await ws.send_str("pong")
                continue
            if msg.type == WSMsgType.TEXT:
                # 插件连上后第一条 hello 上报版本：设置页据此判断「中台设置会不会被旧插件忽略」
                try:
                    data = json.loads(msg.data)
                except Exception:  # noqa: BLE001 - 不是 JSON 就是普通事件，交给广播处理
                    data = None
                if isinstance(data, dict) and data.get("type") == "hello":
                    hub_state.PLUGIN_INFO.update({
                        "name": str(data.get("name") or ""),
                        "version": str(data.get("version") or ""),
                        "at": time.time()})
                    log.info("AstrBot 插件已上报版本 %s（要求 >= %s）",
                             data.get("version") or "?", hub_state.PLUGIN_MIN_VERSION)
    finally:
        clients.discard(ws)
    return ws


async def handle_capture_state(request):
    """两路弹幕采集的实时状态：进程在不在、有没有卡死、最后一条事件多久前。

    状态判定只有 capture_supervisor 一份（pid 文件 + status 心跳），这里只做汇总，
    不在接口里另写一套「活没活」的判断。
    """
    try:
        import capture_supervisor
    except Exception as error:  # noqa: BLE001 - 读不到就明说，别假装正常
        return web.json_response({"ok": False, "error": str(error)[:80]}, status=500)
    out = {}
    try:
        for key, item in capture_supervisor.state().items():
            status = item.get("status") or {}
            at = float(status.get("at") or 0)
            out[key] = {
                "alive": bool(item.get("alive")),
                "hung": bool(item.get("hung")),
                "want": bool(item.get("want")),
                "pid": int(status.get("pid") or 0),
                "messages": int(status.get("messages") or 0),
                "age": round(time.time() - at, 1) if at else -1.0,
                "connected": bool(item.get("connected")),
                "phase": str(item.get("phase") or ""),
                "last_error": str(item.get("last_error") or ""),
                "last_event_at": float(item.get("last_event_at") or 0.0),
                "last_open_at": float(item.get("last_open_at") or 0.0),
                "cookie_fields": int(item.get("cookie_fields") or 0),
            }
    except Exception as error:  # noqa: BLE001 - 汇总失败也要给前端一个明确错误
        return web.json_response({"ok": False, "error": str(error)[:80]}, status=500)
    return web.json_response({"ok": True, "captures": out})


async def handle_capture_restart(request):
    """重启一路弹幕采集（抖音 / B站）：先杀干净再拉起，避免双开重复收弹幕。

    spawn 会阻塞等 pid 落盘（最多 8 秒），所以整段丢线程，别卡住中台事件循环。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 空包/坏包按没传处理
        payload = {}
    key = str(payload.get("key") or request.query.get("key") or "").strip()
    try:
        import capture_supervisor
    except Exception as error:  # noqa: BLE001
        return web.json_response({"ok": False, "error": str(error)[:80]}, status=500)
    if key not in capture_supervisor.CAPTURES:
        return web.json_response({"ok": False, "error": "未知采集：%s" % key}, status=400)
    killed = await asyncio.to_thread(capture_supervisor.kill, key)
    started = await asyncio.to_thread(capture_supervisor.spawn, key)
    connected = bool(started)
    if key == "douyin" and started:
        connected = await asyncio.to_thread(capture_supervisor.wait_connected, key, 25.0)
    current = capture_supervisor.state()[key]
    status = current["status"]
    ok = bool(started and connected)
    log.info("[采集] 手动重启 %s：killed=%s started=%s connected=%s pid=%s",
             capture_supervisor.label(key), killed, started, connected, status.get("pid"))
    return web.json_response({"ok": ok, "key": key,
                              "killed": bool(killed), "started": bool(started),
                              "connected": connected, "phase": current["phase"],
                              "error": "" if ok else (current["last_error"] or "进程已启动，但尚未连接"),
                              "pid": int(status.get("pid") or 0)})


# ---- 2026-11-14：抖音登录（上传 cookie JSON / 退出登录） ----
_HERE = os.path.dirname(os.path.abspath(__file__))
DOUYIN_COOKIE_FILE = os.path.join(_HERE, "data", "douyin_cookie.json")
#: 收礼物必须带的字段（缺一个都可能「显示已登录但收不到礼物」）
COOKIE_NEEDED = ("ttwid", "sessionid", "sid_guard", "odin_tt", "uid_tt")


def _cookie_pairs(raw) -> list:
    """把各种 cookie JSON 形态统一成 [{name,value}]。

    认这三种：编辑插件导出的数组 [{name,value,...}]、浏览器 profile 的
    {cookies:[{name,value}]}、以及直接粘的 "k=v; k=v" 字符串。
    """
    data = raw
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{") or text.startswith("["):
            data = json.loads(text)
        else:
            pairs = []
            for part in text.replace("\n", " ").split(";"):
                name, sep, value = part.strip().partition("=")
                if sep and name.strip() and value.strip():
                    pairs.append({"name": name.strip(), "value": value.strip()})
            return pairs
    if isinstance(data, dict) and isinstance(data.get("cookies"), list):
        data = data["cookies"]
    pairs = []
    for item in data or []:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "").strip()
        if name and value:
            pairs.append({"name": name, "value": value})
    return pairs


async def handle_capture_login(request):
    """上传 cookie JSON → 提字段 → 写盘 → 问一次登录态 → 重启采集。

    只用「真的问到了用户 id」才算登录成功，避免把一段过期 cookie 当成功。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001
        payload = {}
    raw = payload.get("raw")
    if raw is None:
        raw = payload.get("cookies") if payload.get("cookies") is not None else payload.get("cookie")
    try:
        pairs = _cookie_pairs(raw)
    except Exception as error:  # noqa: BLE001 - 文件不是合法 JSON 要说清楚
        return web.json_response({"ok": False, "error": "JSON 解析失败：%s" % str(error)[:60]},
                                 status=400)
    names = [item["name"] for item in pairs]
    missing = [key for key in COOKIE_NEEDED if key not in names]
    if missing:
        return web.json_response({"ok": False,
                                  "error": "缺少关键字段：%s" % ", ".join(missing),
                                  "fields": len(pairs)}, status=400)
    try:
        os.makedirs(os.path.dirname(DOUYIN_COOKIE_FILE), exist_ok=True)
        temp = DOUYIN_COOKIE_FILE + ".tmp"
        with open(temp, "w", encoding="utf-8") as handle:
            json.dump(pairs, handle, ensure_ascii=False, indent=1)
        os.replace(temp, DOUYIN_COOKIE_FILE)
    except OSError as error:
        return web.json_response({"ok": False, "error": "写盘失败：%s" % str(error)[:60]},
                                 status=500)

    # 验真：问到 user id 才算登录成功
    nickname, reason = "", ""
    try:
        from aiohttp import ClientSession, ClientTimeout

        cookie = "; ".join("%s=%s" % (item["name"], item["value"]) for item in pairs)
        headers = {
            "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                           "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"),
            "Referer": "https://live.douyin.com/",
            "Cookie": cookie,
        }
        async with (ClientSession(timeout=ClientTimeout(total=12)) as session,
                    session.get("https://live.douyin.com/webcast/user/me/?aid=6383",
                                headers=headers) as resp):
            data = await resp.json(content_type=None)
        user = (data or {}).get("data") or {}
        if user.get("id"):
            nickname = str(user.get("nickname") or "")
        else:
            reason = str(user.get("message") or "cookie 没登上")
    except Exception as error:  # noqa: BLE001 - 验真失败也照常重启，只是别谎报成功
        reason = "验真请求失败：%s" % str(error)[:60]

    try:
        import capture_supervisor

        await asyncio.to_thread(capture_supervisor.kill, "douyin")
        await asyncio.to_thread(capture_supervisor.spawn, "douyin")
        connected = await asyncio.to_thread(capture_supervisor.wait_connected, "douyin", 25.0)
        current = capture_supervisor.state()["douyin"]
        pid = int(current["status"].get("pid") or 0)
    except Exception as error:  # noqa: BLE001
        return web.json_response({"ok": False, "nickname": nickname,
                                  "error": "采集重启失败：%s" % str(error)[:60]},
                                 status=500)
    log.info("[采集] 抖音登录：%s（%d 个字段），连接=%s", nickname or reason or "未知", len(pairs), connected)
    return web.json_response({"ok": bool(nickname), "nickname": nickname,
                              "error": "" if nickname else reason,
                              "fields": len(pairs), "pid": pid,
                              "connected": connected, "phase": current["phase"],
                              "capture_error": current["last_error"]})


async def handle_capture_logout(request):
    """退出登录：删掉 cookie 文件 + 重启采集（回到游客身份）。"""
    removed = False
    try:
        if os.path.isfile(DOUYIN_COOKIE_FILE):
            os.remove(DOUYIN_COOKIE_FILE)
            removed = True
    except OSError as error:
        return web.json_response({"ok": False, "error": str(error)[:60]}, status=500)
    try:
        import capture_supervisor

        await asyncio.to_thread(capture_supervisor.kill, "douyin")
        await asyncio.to_thread(capture_supervisor.spawn, "douyin")
        pid = int(capture_supervisor.status("douyin").get("pid") or 0)
    except Exception as error:  # noqa: BLE001
        return web.json_response({"ok": False, "error": str(error)[:60]}, status=500)
    log.info("[采集] 抖音已退出登录（删除 cookie=%s）", removed)
    return web.json_response({"ok": True, "removed": removed, "pid": pid})


async def handle_capture_login_state(request):
    """当前登录态：有没有 cookie 文件、里面有多少字段、采集在不在跑。"""
    exists = os.path.isfile(DOUYIN_COOKIE_FILE)
    fields = 0
    if exists:
        try:
            with open(DOUYIN_COOKIE_FILE, encoding="utf-8-sig") as handle:
                fields = len(_cookie_pairs(json.load(handle)))
        except Exception:  # noqa: BLE001 - 文件坏了也照实说 0 个字段
            fields = 0
    try:
        import capture_supervisor

        current = capture_supervisor.state()["douyin"]
        capture = {"alive": current["alive"], "connected": current["connected"],
                   "phase": current["phase"], "pid": int(current["status"].get("pid") or 0)}
    except Exception:  # noqa: BLE001
        capture = {"alive": False, "connected": False, "phase": "stopped", "pid": 0}
    return web.json_response({"ok": True, "logged_in": bool(exists and fields),
                              "cookie_configured": bool(exists and fields),
                              "fields": fields, "capture": capture})


