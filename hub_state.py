"""中台的共享状态：日志、错误记录、TTS/麦克风/屏幕的运行态。

P7 拆分产物（第 7 步）：原来都在 hub.py 顶部。handler 拆到别的模块后，
大家 import 的是同一份对象（就地修改，不重新赋值），所以行为不变。
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
from collections import deque

import config
from logger import get_logger

log = get_logger("hub")
HERE = os.path.dirname(os.path.abspath(__file__))
CFG = config.load()

_tts_cache = {"mtime": 0.0, "params": {}, "model": {}}


LAST_ERROR = {"text": "", "at": 0.0}


LAST_EVENT = {"at": 0.0}


TTS_ACTIVE = {"count": 0, "at": 0.0}  # 正在推的流式语音条数：麦克风要避开，别听见自己


TTS_TEXTS = deque(maxlen=8)  # 刚说过的几句，用来认出电脑里的回声


MIC_STATE = {"speaking": False, "at": 0.0}  # 适配器上报“正在播语音”


MIC_ENABLED = {"on": bool(CFG.get("mic_enable"))}  # 控制台开关：读不读麦克风


TTS_READY = {"waiting": False}


TTS_READY_LOCK = threading.Lock()


LOOK_STATE = {"at": 0.0, "text": "", "count": 0, "window": 0.0}


PENDING_EVENTS = deque(maxlen=400)   # 中台重启期间攒下的弹幕，等适配器连上来一次性补播


def record_error(where: str, error: BaseException) -> None:
    LAST_ERROR.update({"text": f"{where}: {error}"[:200], "at": time.time()})
    log.error(f"{where}: {error}")

def setting_bool(key: str, default: bool = False) -> bool:
    """开关统一从设置注册表读（data/settings.json）。

    读不到才用默认值：以前每个开关各占一个 JSON，中台、控制台、插件各读各的，
    改一处漏一处就是假开关。现在只有一个来源。
    """
    try:
        from lib import settings
        return bool(settings.get(key))
    except Exception as error:  # noqa: BLE001 - 注册表坏了也要能起中台
        print(f"[hub] 读设置 {key} 失败，按默认值 {default}：{error}", file=sys.stderr)
        return bool(default)

TTS_CFG = os.path.join(os.path.expanduser("~"), "data", "config",
                       "astrbot_plugin_GPT_SoVITS_config.json")


TTS_API = "http://127.0.0.1:9880/tts"


VOICE_VOLUME_FILE = os.path.join(HERE, "data", "voice_volume.json")


def mic_busy() -> bool:
    """机器人正在说话时、或开关关掉时，麦克风输入丢掉。"""
    if not MIC_ENABLED["on"]:
        return True
    # 只在真的出声时堵麦克风：合成中（TTS_ACTIVE）不算，提前合成不该让你说话被吞。
    # 放歌也不堵：以前放歌时听不见主播说话，语音对话就永远没反应。
    return bool(MIC_STATE["speaking"] and time.time() - MIC_STATE["at"] < 12)


def port_alive(port: int) -> bool:
    import socket
    with socket.socket() as sock:
        sock.settimeout(1.0)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _watch_tts_ready(timeout: float = 240.0) -> None:
    """后台等 9880 起来再记「就绪」；连点开关只留一个探活线程。"""
    with TTS_READY_LOCK:
        if TTS_READY["waiting"]:
            return
        TTS_READY["waiting"] = True

    def _run() -> None:
        try:
            deadline = time.time() + timeout
            while time.time() < deadline:
                if port_alive(9880):
                    log.info("语音合成：开（就绪）")
                    return
                time.sleep(0.5)
            log.warning("语音合成：开（4 分钟内没起来，看「语音合成9880」窗口）")
        finally:
            TTS_READY["waiting"] = False

    threading.Thread(target=_run, name="tts-ready", daemon=True).start()


def _voice_volume() -> float:
    try:
        with open(VOICE_VOLUME_FILE, "r", encoding="utf-8-sig") as handle:
            return max(0.0, min(1.0, float(json.load(handle).get("volume", 0.7))))
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        return 0.7


def _tts_config() -> dict:
    """把插件配置整份读一次，按文件修改时间缓存。

    只读，不写：配置的归属还是 GPT-SoVITS 插件，插件那边一改（面板保存、删条目），
    中台下一次取参数就跟着变，不用重启。读失败返回 {}，调用方各自回退。
    """
    try:
        mtime = os.path.getmtime(TTS_CFG)
    except OSError:
        return {}
    if _tts_cache["mtime"] != mtime:
        try:
            with open(TTS_CFG, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            _tts_cache.update({
                "mtime": mtime,
                "params": dict(data.get("default_params") or {}),
                # 插件里选的模型（ckpt/pth）：控制台起来时照抄这两个路径给 9880 换一次权重，
                # 插件换模型我们跟着换，但不碰插件目录里的任何文件。
                "model": dict(data.get("model") or {}),
            })
        except Exception as error:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
            record_error("读取 TTS 配置", error)
            return {}
    return _tts_cache


def tts_params() -> dict:
    """参考音频/提示词：插件配置优先，缺失或文件不存在时用交付包自带的默认音色。

    为什么要有兜底：插件配置里的 ref_audio_path / 权重是**那台机器**上的绝对路径，
    换一台机器（或清理过 Documents）就全指向不存在的文件，TTS 直接 503。
    交付包的 第三方\\GPT-SoVITS-推理\\voices\\默认-鸣潮V2\\ 里带了同一套音色，
    这里按 path.tts_dir 找得到就用它（2026-11-13 全新部署实测缺这一步回不了话）。
    """
    params = dict(_tts_config().get("params") or {})
    if params.get("ref_audio_path") and os.path.isfile(str(params["ref_audio_path"])):
        return params
    bundled = _bundled_tts().get("params") or {}
    if bundled:
        merged = dict(bundled)
        merged.update({k: v for k, v in params.items() if k != "ref_audio_path"})
        merged["ref_audio_path"] = bundled["ref_audio_path"]
        return merged
    return params


def tts_model() -> dict:
    """插件选的那套模型权重；插件路径不可用时退回交付包自带的默认音色。"""
    model = dict(_tts_config().get("model") or {})
    usable = {k: v for k, v in model.items()
              if str(v or "").strip() and os.path.isfile(str(v))}
    if len(usable) >= 2:
        return model
    bundled = _bundled_tts().get("model") or {}
    if bundled:
        merged = dict(bundled)
        merged.update(usable)
        return merged
    return model


#: 默认音色缓存：60 秒内不重复读盘（TTS 每句话都会问一次参数）
_BUNDLED = {"at": 0.0, "data": {}}


def _bundled_tts() -> dict:
    """交付包自带的默认音色（<path.tts_dir>\\voices\\默认-鸣潮V2 + 默认参数.json）。"""
    now = time.time()
    if now - float(_BUNDLED["at"]) < 60.0:
        return _BUNDLED["data"]  # type: ignore[return-value]
    data: dict = {}
    try:
        from lib import settings as _settings

        tts_dir = str(_settings.get("path.tts_dir") or "").strip()
        voice = os.path.join(tts_dir, "voices", "默认-鸣潮V2")
        if tts_dir and os.path.isdir(voice):
            params = {}
            raw = os.path.join(tts_dir, "默认参数.json")
            if os.path.isfile(raw):
                with open(raw, "r", encoding="utf-8-sig") as handle:
                    params = dict(json.load(handle) or {})
            ref = str(params.get("ref_audio_path") or "").strip()
            if ref and not os.path.isabs(ref):
                params["ref_audio_path"] = os.path.join(voice, os.path.basename(ref))
            if not params.get("ref_audio_path"):
                fallback = os.path.join(voice, "参考音频.wav")
                if os.path.isfile(fallback):
                    params["ref_audio_path"] = fallback
            model = {}
            for name in os.listdir(voice):
                low = name.lower()
                if low.endswith(".ckpt") and "gpt_path" not in model:
                    model["gpt_path"] = os.path.join(voice, name)
                elif low.endswith(".pth") and "sovits_path" not in model:
                    model["sovits_path"] = os.path.join(voice, name)
            data = {"params": params, "model": model}
    except Exception as error:  # noqa: BLE001 - 兜底失败就按没有处理
        record_error("读取默认音色", error)
        data = {}
    _BUNDLED.update({"at": now, "data": data})
    return data


def _looks_like_own_voice(text: str) -> bool:
    """电脑里这段是不是我们自己刚说的：和自己的语音文本高度相似就不算别人说话。"""
    import difflib

    now = time.time()
    for said, at in list(TTS_TEXTS):
        if now - at > 40:
            continue
        if difflib.SequenceMatcher(None, text, said).ratio() > 0.5:
            return True
    return False

EVENTS_FILE = CFG["events_file"]


def on_barge() -> None:
    """主播插话：解除麦克风闸门，并通知适配器立刻停下当前语音。"""
    MIC_STATE["speaking"] = False
    MIC_STATE["at"] = time.time()
    try:
        with open(EVENTS_FILE, "a", encoding="utf-8") as handle:
            handle.write(json.dumps({"type": "barge", "ts": time.time()}, ensure_ascii=False) + "\n")
    except OSError as error:
        record_error("抢话通知", error)
    log.info("主播插话，已通知适配器停止播放")

# 中台启动时间（/health 用来算 uptime）
# 导入这个模块就等于中台进程起来了，直接记当前时间。
# 以前写死 0.0，于是 /health 的 uptime 实际等于「当前 epoch 秒」（2026-11-08 核查发现）。
STARTED = time.time()

# 连着 /ws 的客户端；广播和 /health 都用这一份
clients: set = set()

#: AstrBot 插件连上 /ws 时会发一条 hello 上报版本。
#: 中台有一部分设置是「中台写、插件读」的（语音直连提供商、弹幕池参数），
#: 插件版本过旧时这些设置会静默失效——设置页要能看到版本对不对。
PLUGIN_INFO: dict = {"name": "", "version": "", "at": 0.0}
PLUGIN_MIN_VERSION = "0.9.290"


def _version_tuple(text: str) -> tuple:
    parts = []
    for piece in str(text or "").split("."):
        try:
            parts.append(int(piece))
        except ValueError:
            parts.append(0)
    return tuple(parts + [0, 0, 0])[:3]


def plugin_status() -> dict:
    """插件版本是否满足当前中台设置项的要求。"""
    version = str(PLUGIN_INFO.get("version") or "")
    ok = bool(version) and _version_tuple(version) >= _version_tuple(PLUGIN_MIN_VERSION)
    return {"name": str(PLUGIN_INFO.get("name") or ""), "version": version,
            "min": PLUGIN_MIN_VERSION, "ok": ok,
            "at": float(PLUGIN_INFO.get("at") or 0.0)}



def _stop_sources() -> None:
    """两种采集都停掉，切平台前先清干净（统一走 capture_supervisor）。"""
    import capture_supervisor

    stopped = capture_supervisor.stop_all()
    if stopped:
        log.info("已停止采集：%s", "、".join(capture_supervisor.label(key) for key in stopped))


def _start_sources(mode: str) -> None:
    """按模式起源：只起独立采集进程，中台不再自己开采集线程。

    B站 / 抖音 共用 capture_supervisor 的一套判断，谁都不许再写第二份，
    否则又会出现「两条采集连同一个房间、每条弹幕进来两遍」（2026-11-08 现场）。
    """
    import capture_supervisor

    cfg = config.load()
    if mode in ("bilibili", "both") and not int(cfg.get("bilibili_room") or 0):
        log.warning("选了 B站 但没填房间号，跳过")
    started = capture_supervisor.start_for_mode(mode)
    for key in started:
        room = cfg.get("bilibili_room") if key == "bilibili" else cfg.get("douyin_room_id")
        log.info("%s 已作为独立进程拉起（房间 %s）", capture_supervisor.label(key), room)
    for key in capture_supervisor.CAPTURES:
        if key in started:
            continue
        if capture_supervisor.want(key) and capture_supervisor.alive(key):
            log.info("%s 由独立进程负责（中台重启不影响采集）", capture_supervisor.label(key))
    if any(capture_supervisor.want(key) and not capture_supervisor.alive(key)
           for key in capture_supervisor.CAPTURES):
        log.warning("有采集独立进程没起来，交给守护重试（中台不再自己开线程采）")


def _douyin_capture_alive() -> bool:
    """独立采集进程还活着吗（统一判据在 capture_supervisor）。"""
    import capture_supervisor

    return capture_supervisor.alive("douyin")


def _bili_status() -> dict:
    # 进程没了就别再拿旧文件说「已连接」：切到只播抖音时 B站 采集是停掉的
    import capture_supervisor

    if not capture_supervisor.alive("bilibili"):
        return {"connected": False, "room_id": 0, "messages": 0,
                "last_error": "采集进程没在跑"}
    try:
        with open(BILI_STATUS_FILE, "r", encoding="utf-8") as handle:
            return json.load(handle) or {}
    except Exception:  # noqa: BLE001 - 起停采集失败要记日志/回 JSON，不能挂住请求
        return {"connected": False, "room_id": 0, "messages": 0,
                "last_error": "采集进程没在跑"}

BILI_STATUS_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "bili_status.json")


