"""中台的用量与工具接口：/usage/*、/tools/*。

P7 拆分产物（第 7 步）：原来都在 hub.py 里。这组 handler 只依赖日志对象，
是最干净的一刀。以后播放/开关/管理三组照同样套路搬。
"""
from __future__ import annotations

import asyncio
import json
import os
import time

from aiohttp import web

import screen_vision
from lib import tools
from logger import get_logger

log = get_logger("hub")


async def _in_thread(func, *args):
    """把会联网、会阻塞的活挪到线程池：中台事件循环不能被工具的 HTTP 拖住。

    2026-11-09 15:13 / 15:19 实测：py-spy 抓到主线程卡在
    `handle_tool_web → lib.tools.web_search → urlopen`，一次联网搜索把
    `/health` 卡了 5.6 秒，watchdog 直接判「中台掉线」。同步 urlopen 一律走这里。
    """
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, func, *args)


async def handle_usage_summary(request):
    """用量汇总：range=today（默认）/ 7d / 30d / 天数。"""
    from lib import usage
    try:
        return web.json_response(usage.summary(request.query.get("range") or "today"))
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON，别让调用方挂住
        log.warning(f"用量汇总失败：{str(error)[:160]}")
        return web.json_response({"ok": False, "error": str(error)[:200]})


async def handle_usage_last(request):
    """最近几笔用量，状态栏和气泡用。"""
    from lib import usage
    try:
        limit = max(1, min(50, int(request.query.get("limit") or 1)))
        return web.json_response(usage.last(limit))
    except Exception as error:  # noqa: BLE001
        log.warning(f"最近用量失败：{str(error)[:160]}")
        return web.json_response({"ok": False, "error": str(error)[:200]})


async def handle_usage_report(request):
    """直连模型自己上报用量（插件直连通道用）。

    body: {model, tok_in, tok_cached, tok_out, channel?, ts?, source?, source_id?, meta?}
    source_id 相同就只记一次，插件重试不会重复计账。
    """
    from lib import usage
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 上报失败要回 JSON，不能把插件请求挂住
        payload = {}
    source = str(payload.get("source") or "direct")
    source_id = payload.get("source_id") or f"{time.time():.6f}-{os.getpid()}"
    try:
        added = usage.record(
            source=source, source_id=source_id,
            channel=str(payload.get("channel") or "live"),
            model=str(payload.get("model") or ""),
            tok_in=int(payload.get("tok_in") or 0),
            tok_cached=int(payload.get("tok_cached") or 0),
            tok_out=int(payload.get("tok_out") or 0),
            ts=float(payload.get("ts") or 0) or time.time(),
            meta=payload.get("meta") if isinstance(payload.get("meta"), dict) else None)
        return web.json_response({"ok": True, "added": bool(added)})
    except Exception as error:  # noqa: BLE001 - 记账失败要明确告诉调用方
        log.warning(f"用量上报失败：{str(error)[:160]}")
        return web.json_response({"ok": False, "error": str(error)[:200]})


async def handle_usage_balance(request):
    """当前余额 + 观测消费 / 充值（官方口径）。查不到返回 ok=false，调用方沿用上次值。"""
    from lib import usage
    try:
        return web.json_response(usage.balance_state())
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON
        log.warning(f"余额查询失败：{str(error)[:160]}")
        return web.json_response({"ok": False, "error": str(error)[:200]})


async def handle_tool_game(request):
    """直连语音的工具：当前游戏状态（星露谷）。

    受「游戏解说」门控：解说关着不查游戏资料（D1），直接告诉模型没开，
    让这一轮变成普通聊天，而不是偷偷读档给人解说。
    """
    try:
        if not screen_vision.game_kb_enabled():
            return web.json_response({"ok": False, "gated": True,
                                      "text": "游戏解说没开，不看游戏数据"})
        return web.json_response(tools.game_state())
    except Exception as error:  # noqa: BLE001 - 工具失败要回 JSON，别让插件挂住
        log.warning(f"读游戏状态失败：{str(error)[:120]}")
        return web.json_response({"ok": False, "text": "游戏状态读不到"})


async def handle_tool_song(request):
    """直连语音的工具：查歌（走本机网易云接口）。"""
    query = str(request.query.get("q") or "")
    try:
        limit = max(1, min(5, int(request.query.get("limit") or 3)))
    except (TypeError, ValueError):
        limit = 3
    try:
        return web.json_response(await _in_thread(tools.song_search, query, limit))
    except Exception as error:  # noqa: BLE001
        log.warning(f"查歌失败：{str(error)[:120]}")
        return web.json_response({"ok": False, "items": [], "text": "查歌失败"})


async def handle_balance_adjust(request):
    """手动校正余额：充了钱或者官方接口读不到时，把真实余额写进快照。

    只记快照（kind=manual、delta=0），不改观测消费；这样「今天花了多少」
    仍然是按调用算出来的那个数，不会被一次充值搅乱。
    """
    from lib import usage

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 空 body 就当没给数值
        payload = {}
    try:
        total = float(payload.get("total"))
    except (TypeError, ValueError):
        return web.json_response({"ok": False, "error": "total 必须是数字"}, status=400)
    if total < 0:
        return web.json_response({"ok": False, "error": "余额不能是负数"}, status=400)
    note = str(payload.get("note") or "")[:60]
    try:
        return web.json_response(usage.adjust_balance(total, note))
    except Exception as error:  # noqa: BLE001 - 落库失败要回 JSON
        log.warning(f"校正余额失败：{str(error)[:120]}")
        return web.json_response({"ok": False, "error": "校正失败"})


async def handle_tool_web(request):
    """直连语音的工具：联网搜索（DuckDuckGo lite）。没开联网时插件不会调这个。

    搜索是同步 urlopen（最长 8 秒），必须在线程里跑：以前在事件循环里直接调，
    一次搜索就能让 /health 停 5.6 秒。
    """
    query = str(request.query.get("q") or "")
    try:
        limit = max(1, min(5, int(request.query.get("limit") or 3)))
    except (TypeError, ValueError):
        limit = 3
    try:
        return web.json_response(await _in_thread(tools.web_search, query, limit))
    except Exception as error:  # noqa: BLE001
        log.warning(f"联网搜索失败：{str(error)[:120]}")
        return web.json_response({"ok": False, "items": [], "text": "联网搜索失败"})


async def handle_speech_claim(request):
    """申请出声权：reply（麦克风回复）优先，能抢解说；返回 (ok, preempted)。"""
    import speech_arbiter

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 空 body 当没给
        payload = {}
    kind = str(payload.get("kind") or "")
    ok, preempted = speech_arbiter.claim(kind)
    return web.json_response({"ok": ok, "preempted": preempted,
                              "speaking": speech_arbiter.state()})


async def handle_speech_release(request):
    """说完释放；只有持有者能释放。"""
    import speech_arbiter

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001
        payload = {}
    speech_arbiter.release(str(payload.get("kind") or ""))
    return web.json_response({"ok": True, "speaking": speech_arbiter.state()})


async def handle_speech_state(request):
    """现在谁在说话。"""
    import speech_arbiter

    return web.json_response(speech_arbiter.state())


async def handle_engage_state(request):
    """主动互动的账：搭过几次、上次搭的谁、上一句是什么。"""
    import viewer_engage

    return web.json_response({"ok": True, **viewer_engage.state()})


async def handle_engage_once(request):
    """手动触发一次主动互动（调试用；条件不满足就不说，返回理由）。"""
    import speech_arbiter
    import viewer_engage

    speaking = bool(speech_arbiter.state().get("speaking"))
    ok, why = viewer_engage.should_engage(speaking=speaking)
    if not ok:
        return web.json_response({"ok": False, "reason": why})
    text = viewer_engage.tick(lambda msg: None, speaking=speaking)
    return web.json_response({"ok": bool(text), "text": text, "reason": why})


async def handle_bubble_show(request):
    """桌宠气泡的唯一写入口：谁说话谁申请，按优先级决定能不能顶掉当前气泡。"""
    import bubble

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 空 body 当没给
        payload = {}
    text = str(payload.get("text") or "").strip()
    if not text:
        # 2026-11-12 修：插件念完语音会发 {"text": "", ...} 来清空气泡
        # （speech_queue._clear_reply_bubble）。这里以前直接 400，
        # 等于「念完清气泡」从没生效，气泡挂着 prio 6 直到 TTL 到期，
        # 欢迎/弹幕回复整段被挡——用户看到的就是「只有麦克风气泡能显示」。
        ok = bubble.clear()
        return web.json_response({"ok": bool(ok)})
    prio = int(payload.get("prio") or 0)
    ttl = int(payload.get("ttl") or 0) or None
    source = str(payload.get("source") or "")
    if not bubble.show(text, prio=prio, ttl=ttl, source=source):
        return web.json_response({"ok": False, "error": "写气泡失败"})
    return web.json_response({"ok": True, "prio": prio})


async def handle_cover_status(request):
    """翻唱能力现状：游戏模式下会返回 cover_allowed=false 和原因。"""
    import queue_svc

    try:
        return web.json_response(queue_svc.cover_status())
    except Exception as error:  # noqa: BLE001 - 读不到也要回 JSON
        log.warning(f"读翻唱状态失败：{str(error)[:100]}")
        return web.json_response({"ok": False, "cover_allowed": False,
                                  "reason": "状态读不到"})


async def handle_ambient_pause(request):
    """暂停背景歌单（退出控制台时用）。

    body 里带 `{"from_exit": true}` 表示这是「退出程序」顺手暂停的：
    中台下次启动会自动恢复，不指望控制台补发 resume（它常常比中台先起、请求超时丢掉）。
    """
    import ambient

    from_exit = False
    try:
        payload = await request.json()
        from_exit = bool((payload or {}).get("from_exit"))
    except Exception:  # noqa: BLE001 - 没 body / 不是 JSON 都按普通暂停
        from_exit = False
    return web.json_response(ambient.pause(lambda msg: log.info(msg), from_exit=from_exit))


async def handle_ambient_resume(request):
    """恢复背景歌单（控制台启动时用）。"""
    import ambient

    return web.json_response(ambient.resume())


ROOT_VOICE_VOLUME = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                  "data", "voice_volume.json")


async def handle_voice_gain(request):
    """语音增益的唯一来源：目标响度换算出的 PCM 倍数 + 滑块值。"""
    import json as _json

    import queue_svc

    slider = 1.0
    try:
        with open(ROOT_VOICE_VOLUME, encoding="utf-8-sig") as handle:  # noqa: ASYNC230 - 小文件、读一次
            slider = float(_json.load(handle).get("volume", 1.0))
    except Exception:  # noqa: BLE001 - 读不到按 1.0
        slider = 1.0
    return web.json_response({"ok": True, "gain": queue_svc.voice_gain(),
                              "slider": slider})


async def handle_voice_pid(request):
    """登记语音播放器 PID：起播登记、播完注销，音量设置据此区分音乐与语音。"""
    import queue_svc

    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 空 body 无意义
        payload = {}
    queue_svc.register_voice_pid(payload.get("pid"), bool(payload.get("on", True)))
    return web.json_response({"ok": True, "pids": len(queue_svc.VOICE_PIDS)})


async def handle_live_off(request):
    """关掉所有「只在直播时需要」的行为，QQ 依赖不动。"""
    import queue_svc

    result = {}
    try:
        result["playback"] = queue_svc.stop_playback()
    except Exception as error:  # noqa: BLE001 - 单项失败不影响其它
        result["playback"] = f"失败：{str(error)[:60]}"
    try:
        import ambient

        result["ambient"] = ambient.pause(lambda msg: log.info(msg))
    except Exception as error:  # noqa: BLE001
        result["ambient"] = f"失败：{str(error)[:60]}"
    try:
        import mic_listen

        mic_listen.stop()
        result["mic"] = "已停"
    except Exception as error:  # noqa: BLE001
        result["mic"] = f"失败：{str(error)[:60]}"
    try:
        import screen_vision

        screen_vision.stop()
        result["vision"] = "已停"
    except Exception as error:  # noqa: BLE001
        result["vision"] = f"失败：{str(error)[:60]}"
    try:
        from lib import speech_bus

        removed = speech_bus.cancel()
        result["proactive"] = f"已取消（{removed} 条待处理）"
    except Exception as error:  # noqa: BLE001 - 取消失败不影响其它停止项
        result["proactive"] = f"失败：{str(error)[:60]}"
    try:
        import speech_arbiter

        speech_arbiter.release("commentary")
        speech_arbiter.release("viewer")
        speech_arbiter.release("mic")
        result["speech"] = "已释放"
    except Exception as error:  # noqa: BLE001
        result["speech"] = f"失败：{str(error)[:60]}"
    log.info(f"直播行为已停止：{result}")
    return web.json_response({"ok": True, **result})


async def handle_app_config(request):
    """应用配置：返回还缺哪些账号信息，供界面提示用户填写。"""
    from lib import appconfig

    if request.method == "POST":
        try:
            payload = await request.json(loads=json.loads)
        except Exception:  # noqa: BLE001 - 空 body 就只同步
            payload = {}
        from lib import settings

        for key, value in (payload.get("set") or {}).items():
            if key in settings.SCHEMA:
                settings.set(key, value)
        result = appconfig.apply_to_files()
        return web.json_response({"ok": True, **result, "missing": appconfig.missing()})
    return web.json_response(appconfig.snapshot())


async def handle_app_version(request):
    """版本信息：界面显示、更新检查都用它。"""
    from lib import version

    payload = version.info()
    payload["ok"] = True
    if request.method == "POST":
        try:
            import update as updater

            # git → 本地更新包 → GitHub：交付包用户通常没有 .git
            info = updater.check_auto()
            payload["update"] = info
        except Exception as error:  # noqa: BLE001 - 查不到就返回原因
            payload["update"] = {"ok": False, "error": str(error)[:100]}
    return web.json_response(payload)


async def handle_app_update(request):
    """执行更新：git 拉取最新代码，数据目录不动。"""
    try:
        import update as updater

        result = updater.apply_auto(timeout=90)
    except Exception as error:  # noqa: BLE001 - 更新失败要把原因返回给界面
        result = {"ok": False, "error": str(error)[:160]}
    if result.get("ok"):
        log.info(f"应用更新完成：{result}")
    else:
        log.warning(f"应用更新失败：{result.get('error')}")
    return web.json_response(result)


async def handle_bubble_clear(request):
    """语音播完清空气泡。"""
    import bubble as _bubble
    try:
        ok = _bubble.clear()
    except Exception as error:  # noqa: BLE001 - 清失败不影响主链路
        log.warning("[气泡] 清空失败：%s", str(error)[:80])
        return web.json_response({"ok": False, "error": "clear failed"})
    return web.json_response({"ok": bool(ok)})
