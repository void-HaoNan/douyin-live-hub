"""直播中台：HTTP + WebSocket 合并成 8897 一个端口；只读事件、广播、播放与语音转发，采集在独立进程。

- HTTP：/state /progress /history /now /art /song/request /pause /resume /skip /volume /health
- WebSocket：/ws 把 data/events.jsonl 的新弹幕推给适配器，不再需要 8888 的 relay
"""

from __future__ import annotations

import os as _os

if _os.name == "nt":
    try:
        import ctypes as _ctypes
        _ctypes.windll.kernel32.SetConsoleTitleW('大肥鱼直播中台 8897')
    except Exception:
        pass

import asyncio
import json
import os
import queue as queue_module
import sys
import threading
import time
import urllib.request

from aiohttp import web

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    from lib.crashlog import install as _install_crashlog
    _install_crashlog("hub", os.path.join(HERE, "data", "hub_fault.log"))
except Exception:
    pass
sys.path.insert(0, HERE)

import ambient
import config
import desktop_listen
import hub_state as state
import idle_bubble
import live_context
import media_watch as media
import mic_listen
import queue_svc as queue
import screen_vision
import song_service
import viewer_engage
from hub_handlers_admin import (
    desktop_listen_enabled,
    handle_capture_login,
    handle_capture_login_state,
    handle_capture_logout,
    handle_capture_restart,
    handle_capture_state,
    handle_health,
    handle_service_restart,
    handle_services,
    handle_ws,
)
from hub_handlers_context import handle_context_live, handle_context_note
from hub_handlers_controls import (
    handle_ambient,
    handle_ambient_play,
    handle_ambient_playlists,
    handle_ambient_preview,
    handle_ambient_songs,
    handle_asr_probe,
    handle_asr_state,
    handle_desktop_enable,
    handle_mic_enable,
    handle_mic_reload,
    handle_mic_state,
    handle_netease_login,
    handle_netease_logout,
    handle_netease_status,
    handle_tts_power,
    handle_tts_stream,
    handle_tts_sync,
    handle_voice_volume,
    handle_volume,
)
from hub_handlers_live import (
    handle_live_source,
    handle_live_source_switch,
)
from hub_handlers_media import (
    handle_art,
    handle_cache_clear,
    handle_cache_stats,
    handle_history,
    handle_now,
    handle_pause,
    handle_playback_stop,
    handle_previous,
    handle_privilege,
    handle_progress,
    handle_queue_clear,
    handle_replay,
    handle_resume,
    handle_skip,
    handle_snapshot,
    handle_song_credits,
    handle_song_request,
    handle_state,
)
from hub_handlers_screen import (  # noqa: F401
    _screen_vision_on,
    _set_screen_vision,
    handle_affinity,
    handle_affinity_export,
    handle_affinity_import,
    handle_game_commentary,
    handle_game_mode,
    handle_game_profile,
    handle_screen_look,
    handle_screen_target,
    handle_screen_vision,
    handle_screens,
    setting_bool,
)
from hub_handlers_turns import (
    handle_turn_claim,
    handle_turn_trace,
    handle_turns_today,
)
from hub_handlers_usage import (
    handle_ambient_pause,
    handle_ambient_resume,
    handle_app_config,
    handle_app_update,
    handle_app_version,
    handle_balance_adjust,
    handle_bubble_clear,
    handle_bubble_show,
    handle_cover_status,
    handle_engage_once,
    handle_engage_state,
    handle_live_off,
    handle_speech_claim,
    handle_speech_release,
    handle_speech_state,
    handle_tool_game,
    handle_tool_song,
    handle_tool_web,
    handle_usage_balance,
    handle_usage_last,
    handle_usage_report,
    handle_usage_summary,
    handle_voice_gain,
    handle_voice_pid,
)
from hub_state import (  # noqa: F401
    EVENTS_FILE,
    LAST_ERROR,
    LAST_EVENT,
    LOOK_STATE,
    MIC_ENABLED,
    MIC_STATE,
    PENDING_EVENTS,
    STARTED,
    TTS_ACTIVE,
    TTS_API,
    TTS_READY,
    TTS_READY_LOCK,
    TTS_TEXTS,
    _tts_cache,
    clients,
    log,
    mic_busy,
    on_barge,
    port_alive,
    record_error,
    tts_params,
)
from lib import log_rotate, notice_bus, song_watch, tmp_clean
from logger import get_logger

CFG = config.load()
PORT = int(CFG["hub_port"])
LOG_FILE = CFG["log_file"]
_NOTICE_QUEUE = queue_module.Queue()


async def _notice_pump() -> None:
    while True:
        notice = await asyncio.to_thread(_NOTICE_QUEUE.get)
        payload = json.dumps(notice, ensure_ascii=False)
        for ws in list(clients):
            try:
                await ws.send_str(payload)
            except Exception:
                clients.discard(ws)


def mic_enabled_saved() -> bool:
    """控制台「读麦克风」的真实状态。"""
    return setting_bool("mic.enabled", bool(CFG.get("mic_enable")))


MIC_ENABLED["on"] = mic_enabled_saved()

log = get_logger("hub")


async def get_volume(request):
    return web.json_response({"ok": True, "volume": round(queue._load_volume(), 2)})


# 桌宠动作这条链路已经删了（2026-11-01 用户决定）：中台和适配器都不再写 action.json，
# 桌宠只留气泡（say.txt），动作交给它自己的随机链。


EVENTS_OFFSET_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "events_offset.json")


def _load_events_offset() -> int:
    try:
        with open(EVENTS_OFFSET_FILE, "r", encoding="utf-8") as handle:
            return int(json.load(handle).get("offset") or 0)
    except Exception:
        return 0


def _save_events_offset(position: int) -> None:
    try:
        with open(EVENTS_OFFSET_FILE, "w", encoding="utf-8") as handle:
            json.dump({"offset": int(position)}, handle)
    except Exception:
        pass


ROTATE_EVERY_TICKS = 150  # tail 每 0.4 秒一轮，150 轮≈60 秒看一次滚动


def data_files_to_rotate() -> list[str]:
    """hub 负责滚的两个追加型大文件；断点文件 events_offset.json 不算。"""
    return [EVENTS_FILE, os.path.join(os.path.dirname(EVENTS_FILE), "chat_log.jsonl")]


def _rotate_data_files() -> list[tuple[str, int]]:
    """滚一把，返回真正滚过的 [(路径, 字节数)]；没到量、或者那一刻正被占用就是空列表。"""
    return log_rotate.rotate_all(data_files_to_rotate())


async def tail_events(app):
    """把 events.jsonl 的新行广播给所有连接的适配器。

    2026-11-03：以前从文件末尾开始读，中台一重启，重启那段时间的弹幕就永远丢了。
    现在从上次读到的位置接着读，没有客户端时先攒着，等适配器连上来再补播。
    补播只收 120 秒内的：更老的是历史，重放会导致一上来就刷屏回复。
    """
    size = os.path.getsize(EVENTS_FILE) if os.path.isfile(EVENTS_FILE) else 0
    if os.path.isfile(EVENTS_OFFSET_FILE):
        saved = _load_events_offset()
        position = saved if 0 <= saved <= size else 0
    else:
        # 第一次跑没有断点：从末尾开始，别把历史弹幕当成「刚丢的」补播
        position = size
        _save_events_offset(position)
    fresh_after = time.time() - 120
    ticks = 0
    while True:
        try:
            size = 0
            if os.path.isfile(EVENTS_FILE):
                size = os.path.getsize(EVENTS_FILE)
                if size < position:
                    position = 0
                if size > position:
                    with open(EVENTS_FILE, "r", encoding="utf-8") as handle:
                        handle.seek(position)
                        for line in handle:
                            line = line.strip()
                            if not line:
                                continue
                            LAST_EVENT["at"] = time.time()
                            # 现场汇总也要看这条（弹幕/主播语音）：喂进内存环形缓冲，
                            # 不另起一个读 events.jsonl 的线程——同一个文件两份读法会打架。
                            live_context.feed(line)
                            try:
                                event = json.loads(line)
                                picked = song_watch.feed(line)
                                if picked or str(event.get("type") or "") == "gift":
                                    result = await asyncio.to_thread(song_service.submit_event, event)
                                    if result.get("duplicate"):
                                        log.info("[歌曲指令] 重复事件：%s", result.get("note") or "已受理")
                                    elif not result.get("ok") and not result.get("ignored"):
                                        log.info("[歌曲指令] 拒绝：%s（%s）",
                                                 result.get("note") or "未受理", result.get("reason") or "")
                            except Exception as error:  # noqa: BLE001 - 业务失败不能断广播
                                log.warning("[歌曲指令] 处理失败：%s", error)
                            if clients:
                                for ws in list(clients):
                                    try:
                                        await ws.send_str(line)
                                    except Exception:
                                        clients.discard(ws)
                            else:
                                try:
                                    ts = float(json.loads(line).get("ts") or 0)
                                except Exception:
                                    ts = 0.0
                                if ts >= fresh_after:
                                    PENDING_EVENTS.append(line)
                        position = handle.tell()
                        _save_events_offset(position)
        except Exception:
            pass
        ticks += 1
        if ticks % ROTATE_EVERY_TICKS == 0 and position >= size:
            # 只在读到的位置追平文件末尾时滚：滚动只是改名，内容都还在 .old 里，
            # 但还没广播出去的行如果被一起切过去，重启后就不会再推了，等追平最稳。
            for rotated_path, rotated_size in _rotate_data_files():
                log.info("[维护] %s 到 %.1f MB，滚成 .old（旧内容留在同名 .old 里）",
                         os.path.basename(rotated_path), rotated_size / (1024 * 1024))
                if os.path.normcase(os.path.abspath(rotated_path)) == \
                        os.path.normcase(os.path.abspath(EVENTS_FILE)):
                    # 新文件从 0 开始，断点必须跟着归零，否则下次启动会去读一个不存在的位置。
                    position = 0
                    _save_events_offset(0)
        await asyncio.sleep(0.4)


def _start_live_source() -> None:
    cfg = config.load()
    mode = str(cfg.get("live_mode") or cfg.get("live_source") or "douyin")
    log.info("直播源模式：%s", mode)
    state._start_sources(mode)


def _single_instance() -> bool:
    """同一个 8897 只允许一个中台：命名互斥量，后来者打印一行就退出。

    以前端口冲突靠 site.start 抛错来挡，但中台启动前半段（读配置、起线程）
    已经跑了，残留进程照样会在后台放歌。现在进门先抢锁，抢不到立刻退。
    """
    try:
        import ctypes

        # use_last_error + get_last_error：直接读 GetLastError() 会被后续 API 调用冲掉，
        # 判不出「已经有一个在跑」，结果起两个中台抢 8897。
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        handle = kernel32.CreateMutexW(None, False, "Global\\pymss_hub_8897")
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
        globals()["_HUB_MUTEX"] = handle
        return True
    except Exception:
        return True


def _kill_orphan_players() -> None:
    """启动时收掉所有不属于本次运行的 ffplay。

    中台重启后，旧播放器进程会挂在后台继续放歌，新实例又按恢复逻辑起一首，
    两首叠在一起。启动第一件事就把它们全清掉，之后再按正常流程播放。

    2026-11-03：以前用 wmic 列举进程，Win11 已经移除 wmic，每次都报
    「清理残留播放器失败：[WinError 2] 系统找不到指定的文件」。改用 psutil。
    """
    try:
        import psutil
    except Exception as error:
        log.warning("清理残留播放器失败（没有 psutil）：%s", str(error)[:60])
        return
    killed = 0
    for proc in psutil.process_iter(["pid", "name"]):
        try:
            if (proc.info.get("name") or "").lower() != "ffplay.exe":
                continue
            proc.kill()
            killed += 1
        except Exception:
            continue
    if killed:
        log.info("收掉 %d 个上次没退干净的播放器", killed)


def _clean_tmp_on_start() -> None:
    """启动时清一次 data/tmp：RVC / gradio 的中间 wav 一个几十 MB，攒一天就几百 MB。"""
    try:
        from lib import apppaths

        removed, freed = tmp_clean.clean(os.path.join(apppaths.app_dir(), "data", "tmp"))
    except Exception as error:
        log.warning("[维护] 清临时目录失败：%s", str(error)[:100])
        return
    if removed:
        log.info("[维护] data/tmp 清掉 %d 个过期临时文件，回收 %.1f MB",
                 removed, freed / (1024 * 1024))


def _screen_interval() -> float:
    """普通识别采样间隔：优先读设置注册表，没配再退回老配置。"""
    try:
        from lib import settings
        return float(settings.get("screen.interval"))
    except Exception:
        return float(config.load().get("screen_vision_interval", 3.0))


#: 暖机节奏：以前每 90 秒真合成一句「嗯」，没人时整夜空烧 GPU（2026-11-09 审计）。
#: 现在启动暖一次，之后 10 分钟一次，而且只在最近 10 分钟有人互动时才做。
TTS_WARM_INTERVAL = 600.0
TTS_WARM_IDLE = 600.0


def _tts_warm_once() -> None:
    """给 9880 发一句极短的合成请求，让模型、显存和图保持热态。"""
    if not port_alive(9880) or TTS_ACTIVE["count"] > 0:
        return
    if time.time() - float(TTS_ACTIVE["at"] or 0) < 60:
        return          # 刚合成过，不用再烫
    params = tts_params()
    if not params:
        return
    body = dict(params)
    body.update({"text": "嗯", "text_lang": "zh",
                 "streaming_mode": False, "media_type": "raw"})
    request = urllib.request.Request(
        TTS_API, data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=20) as response:
        response.read(2048)   # 拿到首包就够，剩下的丢掉
    log.info("语音合成：已提前热机")


def _tts_warm_loop() -> None:
    """启动暖一次，之后只在有人互动的时间段里低频补热。

    实测首包冷的时候一秒多，热态约零点六秒；但没必要整夜每 90 秒真合成一次，
    人不在的时候让模型自然冷却就行。
    """
    time.sleep(30)          # 等 TTS 服务起来，太早探不到端口
    try:
        _tts_warm_once()
    except Exception as error:  # noqa: BLE001 - 预热失败不影响主流程
        log.debug("语音合成预热失败：%s", str(error)[:60])
    while True:
        time.sleep(TTS_WARM_INTERVAL)
        try:
            if time.time() - float(LAST_EVENT["at"] or 0) > TTS_WARM_IDLE:
                continue    # 最近没人互动，别烧 GPU
            _tts_warm_once()
        except Exception as error:  # noqa: BLE001 - 预热失败不影响主流程
            log.debug("语音合成预热失败：%s", str(error)[:60])


async def main():
    try:
        from lib import settings as _settings
        _settings.import_legacy()
    except Exception:
        pass
    _kill_orphan_players()
    if not _single_instance():
        log.error("8897 已经有一个中台在跑，本次不重复启动")
        return
    _clean_tmp_on_start()
    try:
        # 先把待播队列读回来，再恢复上次那首；顺序反了会先写一次空队列把歌冲掉
        restored = queue.load_queue()
        if restored:
            log.info(f"恢复待播队列：{restored} 首")
        resumed = queue.restore_last()  # 上次播到一半的歌：先接上，别让背景歌单抢
        if not resumed:
            # 没有可恢复的：不自动补播（用户要求启动只加载、不自动播放），
            # 由用户手动点播放或开背景歌单
            log.info("没有可恢复的播放，等待手动播放")
    except Exception as error:
        log.warning(f"恢复上次播放失败: {str(error)[:100]}")
    threading.Thread(target=media.watch, daemon=True).start()
    live_context.start_summary(printer=lambda msg: log.info(msg))
    def _ambient_after_netease() -> None:
        """网易云没起来就别让背景歌单抢跑：开机时 3003 常常比中台晚几秒，
        抢跑的结果是一首首「拿不到直链被跳过」（2026-11-08 重启后现场）。

        以前只等 120 秒，超时就永远不再开自动播放，面板却还显示「开」——
        用户看到的是歌单开着、歌却一直不出（2026-11-08 实测）。现在改成一直等：
        每 2 秒探一次，每分钟打一行日志，网易云哪天起来就哪天开始放。
        """
        from lib.service_health import wait_port

        def _tell(seconds: float) -> None:
            log.info(f"[背景歌单] 还在等网易云接口（已等 {int(seconds)} 秒）")

        wait_port(3003, timeout=None, interval=2.0, on_wait=_tell, every=60.0)
        log.info("[背景歌单] 网易云已就绪，背景歌单待命（暂停中，点播放才开始）")
        try:
            ambient.watch(printer=lambda msg: log.info(msg))
        except Exception as error:  # noqa: BLE001 - 背景歌单坏了不影响直播
            log.warning(f"[背景歌单] 自动播放退出：{str(error)[:80]}")

    threading.Thread(target=_ambient_after_netease, daemon=True).start()
    # 启动就把「设置里粘的网易云 cookie」验一遍：不然界面一直显示未登录，
    # 用户以为每次都得重新复制。放后台线程，别拖慢中台起来。
    def _sync_netease_login():
        try:
            from_settings = ambient.sync_from_settings()
            nickname = str(ambient.LOGIN.get("nickname") or "")
            uid = str(ambient.LOGIN.get("uid") or "")
            if uid:
                source = "设置里的 cookie" if from_settings else "上次保存的登录"
                log.info(f"网易云已登录：{nickname}（来源：{source}）")
            else:
                log.info("网易云还没登录（设置里没填 cookie，或那段已过期）")
        except Exception as error:  # noqa: BLE001 - 登录同步失败不能影响中台
            log.warning(f"网易云登录同步失败：{str(error)[:80]}")

    threading.Thread(target=_sync_netease_login, daemon=True).start()
    # 模型提供商改成「直接读 AstrBot」了（1.1.102）：不再把 provider 指到本机代理，
    # 设置里只选 AstrBot 的提供商 id，地址/key/模型由控制台保存时从 AstrBot 读出来写进配置。
    _start_live_source()
    if _screen_vision_on():
        threading.Thread(
            target=lambda: screen_vision.start(
                _screen_interval(),
                lambda msg: log.info(msg),
            ),
            daemon=True,
        ).start()
    threading.Thread(target=queue.worker, daemon=True).start()
    threading.Thread(target=queue.cache_watch, daemon=True).start()
    threading.Thread(target=queue._prepare_worker, daemon=True).start()
    # 没人互动时按当前游戏随机冒固定台词（静默超过 idle_gap 才开始，之后每隔 idle_interval 一条）
    try:
        from lib import appconfig

        migrated = appconfig.import_from_files()
        if migrated.get("imported"):
            log.info(f"账号配置已从旧文件导入：{migrated['imported']}")
        info = appconfig.apply_to_files()
        if info.get("written"):
            log.info(f"账号配置已同步：{info['written']}")
    except Exception as error:  # noqa: BLE001 - 同步失败不影响启动
        log.warning(f"账号配置同步失败：{str(error)[:80]}")
    idle_bubble.start(lambda msg: log.info(msg))
    try:
        import fun_recall
        from lib import speech_bus

        speech_bus.start(lambda msg: log.info(msg))
        fun_recall.start(lambda msg: log.info(msg))
    except Exception as error:  # noqa: BLE001 - 主动聊天坏了不影响开播
        log.warning(f"主动聊天没起来：{str(error)[:80]}")
    # 游戏模式下主动找观众搭话（观众优先，条件不满足就静默）
    viewer_engage.start(lambda msg: log.info(msg))
    # 记账采集：功能开关关着就什么都不做（默认关，P2 验收后再打开）
    try:
        import billing_svc
        billing_svc.start()
    except Exception as error:  # noqa: BLE001 - 记账起不来不能拦住直播
        log.warning(f"记账服务启动失败：{str(error)[:160]}")
    if desktop_listen_enabled():
        desktop_listen.start(printer=lambda msg: log.warning(msg) if "失败" in msg else log.info(msg))
    if MIC_ENABLED["on"]:
        mic_listen.start(mic_busy, printer=lambda msg: log.warning(msg) if "失败" in msg else log.info(msg), on_barge=on_barge)
    threading.Thread(target=_tts_warm_loop, daemon=True).start()
    # 语音跟着 GPT-SoVITS 插件走：打开控制台时对齐一次 9880 的模型权重（只做一次，不轮询）
    try:
        from lib import tts_sync

        tts_sync.start()
    except Exception as error:  # noqa: BLE001 - 同步线程起不来不影响直播
        log.warning(f"语音同步没起来：{str(error)[:80]}")

    app = web.Application()
    app.add_routes([
        web.post("/tts/power", handle_tts_power),
 web.post("/bubble/show", handle_bubble_show),
 web.post("/bubble/clear", handle_bubble_clear),
 web.post("/live/off", handle_live_off),
 web.post("/speech/claim", handle_speech_claim),
 web.post("/speech/release", handle_speech_release),
 web.get("/speech/state", handle_speech_state),
        web.get("/state", handle_state),
    web.get("/context/live", handle_context_live),
    web.post("/context/note", handle_context_note),
    web.get("/snapshot", handle_snapshot),
        web.get("/progress", handle_progress),
        web.get("/history", handle_history),
        web.get("/now", handle_now),
        web.get("/art", handle_art),
        web.get("/health", handle_health),
        web.get("/usage/summary", handle_usage_summary),
        web.get("/usage/last", handle_usage_last),
        web.get("/usage/balance", handle_usage_balance),
 web.post("/usage/balance/adjust", handle_balance_adjust),
        web.post("/usage/report", handle_usage_report),
        web.get("/tools/game", handle_tool_game),
        web.get("/tools/song", handle_tool_song),
        web.get("/tools/web", handle_tool_web),
        web.get("/screen/vision", handle_screen_vision),
        web.post("/screen/vision", handle_screen_vision),
        web.get("/game/profile", handle_game_profile),
        web.post("/game/profile", handle_game_profile),
        web.get("/game/commentary", handle_game_commentary),
 web.get("/game/mode", handle_game_mode),
 web.get("/cover/status", handle_cover_status),
 web.get("/cache/stats", handle_cache_stats),
 web.post("/cache/clear", handle_cache_clear),
 web.get("/voice/gain", handle_voice_gain),
 web.get("/app/version", handle_app_version),
 web.post("/app/version", handle_app_version),
 web.post("/app/update", handle_app_update),
 web.get("/app/config", handle_app_config),
 web.post("/app/config", handle_app_config),
 web.post("/voice/pid", handle_voice_pid),
 web.get("/engage/state", handle_engage_state),
 web.post("/engage/once", handle_engage_once),
        web.post("/game/commentary", handle_game_commentary),
        web.post("/screen/look", handle_screen_look),
        web.get("/ambient", handle_ambient),
        web.post("/ambient", handle_ambient),
        web.post("/ambient/play", handle_ambient_play),
        web.post("/ambient/pause", handle_ambient_pause),
        web.post("/ambient/resume", handle_ambient_resume),
        web.get("/ambient/preview", handle_ambient_preview),
        web.get("/ambient/playlists", handle_ambient_playlists),
        web.get("/ambient/songs", handle_ambient_songs),
        web.post("/netease/login", handle_netease_login),
        web.get("/netease/status", handle_netease_status),
    web.post("/netease/logout", handle_netease_logout),
        web.get("/volume", get_volume),
        web.get("/affinity", handle_affinity),
        web.get("/affinity/export", handle_affinity_export),
        web.post("/affinity/import", handle_affinity_import),
        web.get("/volume/voice", handle_voice_volume),
        web.get("/ws", handle_ws),
        web.post("/tts/stream", handle_tts_stream),
        web.post("/turn/trace", handle_turn_trace),
        web.post("/turn/claim", handle_turn_claim),
        web.get("/turns/today", handle_turns_today),
        web.get("/tts/sync", handle_tts_sync),
        web.post("/mic/state", handle_mic_state),
        web.post("/mic/enable", handle_mic_enable),
    web.post("/mic/reload", handle_mic_reload),
    web.get("/asr/state", handle_asr_state),
    web.post("/asr/probe", handle_asr_probe),
        web.post("/desktop/enable", handle_desktop_enable),
        web.get("/live/source", handle_live_source),
        web.get("/privilege", handle_privilege),
        web.post("/live/source", handle_live_source_switch),
        web.get("/screen/screens", handle_screens),
        web.post("/screen/target", handle_screen_target),
        web.post("/song/request", handle_song_request),
        web.get("/song/credits", handle_song_credits),
        web.post("/pause", handle_pause),
        web.post("/playback/stop", handle_playback_stop),
        web.post("/resume", handle_resume),
        web.post("/skip", handle_skip),
        web.post("/queue/clear", handle_queue_clear),
        web.post("/replay", handle_replay),
    web.post("/history/prev", handle_previous),
        web.post("/volume", handle_volume),
        web.post("/volume/voice", handle_voice_volume),
        web.get("/services", handle_services),
        web.post("/services/restart", handle_service_restart),
        # 2026-11-14：弹幕采集的独立重启（抖音 / B站），设置页两个按钮调这里
        web.get("/capture/state", handle_capture_state),
        web.post("/capture/restart", handle_capture_restart),
        # 抖音登录：上传 cookie JSON / 退出登录 / 查登录态
        web.get("/capture/login", handle_capture_login_state),
        web.post("/capture/login", handle_capture_login),
        web.post("/capture/logout", handle_capture_logout),
    ])
    # 关掉 aiohttp 的访问日志：控制台和悬浮窗每���秒轮询一次 /state、/progress，
    # 不关的话整个标签全是 GET 记录，真正的状态日志被淹没。
    import logging as _logging
    _logging.getLogger("aiohttp.access").setLevel(_logging.WARNING)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", PORT)
    try:
        await site.start()
    except OSError as error:
        if getattr(error, "errno", 0) == 10048 or "10048" in str(error):
            log.error("8897 已经被占用：多半是已经有一个中台在跑，本次不重复启动")
            print("\033[31m[重复启动] 8897 已被占用，已经有一个中台在跑；这次不再开新窗口。\033[0m")
            return
        raise
    log.info(f"中台已启动 http://127.0.0.1:{PORT} （ws 同端口 /ws）")
    # W8：启动日志写清版本和包目录，出问题第一眼能确认跑的是哪份（2026-11-11）
    try:
        from lib import apppaths as _apppaths
        from lib import version as _version

        log.info("版本 %s，包目录 %s", _version.version(), _apppaths.app_dir())
    except Exception as _error:  # noqa: BLE001 - 版本行失败不影响启动
        log.warning("写版本行失败：%s", _error)
    # AstrBot 的数据（插件、提供商配置、用量库、记忆库）是**共享**的：中台只读不写，
    # 新装的控制台也直接用它，所以「新装没填 Key 也能回话」是预期行为（用户明确要求）。
    # 打一行出来，免得排查时以为控制台自己存了另一份配置（2026-11-13 部署实测）。
    log.info("AstrBot 数据（共享，只读）：%s", os.path.join(os.path.expanduser("~"), "data"))
    # V3：4 GB 卡别硬撑翻唱；显存够的机器不动
    try:
        _vram = queue.vram_snapshot() or {}
        _total = int(_vram.get("total") or 0)
        if 0 < _total < 6000:
            from lib import settings as _settings

            if bool(_settings.get("voice.rvc_enabled")):
                _settings.set("voice.rvc_enabled", False)
                log.warning("显存只有 %d MB，已自动关闭 RVC 翻唱", _total)
    except Exception as _error:  # noqa: BLE001 - 探测失败按显存充足处理
        log.warning("显存探测失败：%s", _error)
    notice_bus.set_sink(_NOTICE_QUEUE.put)
    notice_task = asyncio.create_task(_notice_pump())
    try:
        await tail_events(app)
        await asyncio.Event().wait()
    finally:
        notice_task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
