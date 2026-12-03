"""中台的屏幕/游戏/好感度接口：/screen/*、/game/*、/affinity*。

P7 拆分产物（第 7 步）：原来都在 hub.py 里。开关状态统一读设置注册表（hub_state.setting_bool），
屏幕识别的启动/停止也放在这里，hub 反过来 import 这两个 helper 给启动流程用。
"""
from __future__ import annotations

import asyncio
import json
import time

from aiohttp import web

import screen_vision
from hub_state import HERE, LOOK_STATE, log, setting_bool
from lib import game_profile


def _screen_vision_on() -> bool:
    return setting_bool("screen.enabled", False)


def _set_screen_vision(on: bool) -> bool:
    try:
        from lib import settings
        settings.set("screen.enabled", bool(on))
    except Exception as error:  # noqa: BLE001 - 落盘失败只影响下次启动读回
        log.warning(f"写屏幕识别开关失败：{error}")
    if on:
        screen_vision.start(1.0, lambda msg: log.info(msg))   # 一秒一帧，模型调用另有 3 秒间隔
    else:
        screen_vision.stop()
    return on




async def handle_affinity_export(request):
    """一键导出好感度（livingmemory 同格式），同时落一份备份文件。"""
    try:
        import affinity
        path = affinity.export_file()
        payload = affinity.export_payload()
        payload["file"] = path
        return web.json_response(payload)
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
        return web.json_response({"ok": False, "error": str(error)[:200]}, status=500)


async def handle_affinity_import(request):
    """导入 livingmemory 格式的好感度/记忆；合并时取较高分。"""
    try:
        payload = await request.json(loads=json.loads)
        import affinity
        return web.json_response({"ok": True, **affinity.import_payload(payload)})
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
        return web.json_response({"ok": False, "error": str(error)[:200]}, status=400)


async def handle_affinity(request):
    """好感度查询：带 user 查单个人，不带就返回排行榜。"""
    user = str(request.query.get("user") or "").strip()
    platform = str(request.query.get("platform") or "").strip()
    user_id = str(request.query.get("uid") or "").strip()
    try:
        import affinity
    except Exception:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
        import sys
        sys.path.insert(0, HERE)
        import affinity
    keyword = str(request.query.get("q") or "").strip()
    if keyword:
        return web.json_response({"ok": True, "matches": affinity.search_names(keyword, 8)})
    if user:
        item = affinity.snapshot(user, platform, user_id)
        return web.json_response({"ok": True, "item": item,
                                  "hint": affinity.hint_for(user, platform, user_id, item=item)})
    return web.json_response({"ok": True, "top": affinity.top(int(request.query.get("limit") or 10))})


async def handle_screens(request):
    """屏幕列表 + 当前识别范围。"""
    return web.json_response({"ok": True, "screens": screen_vision.screens(),
                              "target": screen_vision.capture_target()})


async def handle_screen_target(request):
    """设置识别哪块屏：all / 1 / 2 …，写进 screen_vision.json。"""
    payload = await request.json(loads=json.loads)
    value = screen_vision.set_target(str(payload.get("value") or "all"))
    log.info("[屏幕视觉] 识别范围改为 %s", value)
    return web.json_response({"ok": True, "target": value})


async def handle_screen_look(request):
    """模型理解不了时按需看一眼屏幕；8 秒内复用上次结果，别反复截图。

    和「屏幕识别」开关绑死：开关关着就一次都不截，直接告诉模型没开。
    以前这里不判断开关，聊天时模型自己决定就能截屏，用户并不知情。
    """
    if not _screen_vision_on():
        return web.json_response({"ok": False, "text": "屏幕识别没开，主播没允许看屏幕", "cached": False})
    now = time.time()
    if now - LOOK_STATE["at"] < 8.0 and LOOK_STATE["text"]:
        return web.json_response({"ok": True, "text": LOOK_STATE["text"], "cached": True})
    loop = asyncio.get_running_loop()
    text = await loop.run_in_executor(None, screen_vision.look, lambda msg: log.info(msg))
    fresh = bool(text)
    if not fresh:
        # 视觉模型偶尔返回空（超时、被掐断、只吐了空白）。以前直接把空串交给调用方，
        # 插件那边只能跟主播说「看不见屏幕」（2026-11-13 实测：日志有描述，模型说看不到）。
        # 这里退回最近一次成功的结果并标明 stale，宁可给稍旧的画面也别给空。
        fallback = str(LOOK_STATE.get("text") or "").strip()
        if not fallback:
            fallback = str(screen_vision.snapshot().get("text") or "").strip()
        if fallback:
            log.warning("[屏幕视觉] 这次没看成功，退回上一次的描述（%d 字，已 %.0f 秒）",
                        len(fallback), max(0.0, now - float(LOOK_STATE.get("at") or 0)))
            text = fallback
    else:
        LOOK_STATE["at"] = time.time()
        LOOK_STATE["text"] = text
    return web.json_response({"ok": bool(text), "text": text,
                              "cached": False, "stale": not fresh})


async def handle_screen_vision(request):
    if request.method == "POST":
        try:
            payload = await request.json(loads=json.loads)
        except Exception:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
            payload = {}
        on = _set_screen_vision(bool(payload.get("on")))
        data = screen_vision.snapshot()
        data["enabled"] = on
        return web.json_response(data)
    data = screen_vision.snapshot()
    data["enabled"] = _screen_vision_on()
    return web.json_response(data)


async def handle_game_profile(request):
    """游戏模式：按具体游戏选 ROI 和解说侧重（同是 FPS，Apex 和三角洲也要分开）。"""
    if request.method == "POST":
        try:
            payload = await request.json(loads=json.loads)
        except Exception:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
            payload = {}
        # 2026-11-14：解说已经并入统一上下文，不再有「总开关」能拦住选游戏。
        # 用户要求：选了游戏就自动打开「屏幕识别」和「电脑声音」，用上次选好的配置。
        from lib import settings as _settings

        selected = game_profile.select(str(payload.get("id") or "none"))
        auto = []
        if selected != "none":
            try:
                if not bool(_settings.get("screen.enabled")):
                    _settings.set("screen.enabled", True)
                    auto.append("screen")
                if not bool(_settings.get("desktop.enabled")):
                    _settings.set("desktop.enabled", True)
                    auto.append("desktop")
            except Exception as error:  # noqa: BLE001 - 开不了也要能选游戏
                log.warning("随游戏模式自动开屏幕/电脑声音失败：%s", error)
        data = screen_vision.snapshot()
        return web.json_response({"ok": True, "selected": selected, "auto_enabled": auto,
                                  "game": data.get("game"), "text": data.get("text")})
    return web.json_response({
        "ok": True,
        "selected": game_profile.selected(),
        "profiles": [{"id": p.get("id"), "name": p.get("name"),
                      "needs_calibration": bool(p.get("needs_calibration"))}
                     for p in game_profile.profiles()],
    })


async def handle_game_commentary(request):
    """游戏解说总开关：关掉后游戏模式选择不了，也不解说不出声。"""
    if request.method == "POST":
        try:
            payload = await request.json(loads=json.loads)
        except Exception:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
            payload = {}
        on = bool(payload.get("on"))
        try:
            from lib import settings
            settings.set("commentary.enabled", on)
        except Exception as error:  # noqa: BLE001 - 落盘失败要记下来
            log.warning(f"写解说开关失败：{error}")
        return web.json_response({"ok": True, "on": on})
    return web.json_response({"ok": True, "on": screen_vision.commentary_on()})


async def handle_game_mode(request):
    """游戏模式当前状态：翻唱让不让跑、为什么。只读。"""
    from lib import game_mode

    try:
        from lib import viewer_activity

        payload = dict(game_mode.snapshot())
        payload.update({"viewers": viewer_activity.snapshot()})
        return web.json_response({"ok": True, **payload})
    except Exception as error:  # noqa: BLE001 - 读不到就回默认值
        log.warning(f"读游戏模式失败：{str(error)[:100]}")
        return web.json_response({"ok": False, "active": False, "cover_allowed": True})
