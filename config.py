# -*- coding: utf-8 -*-
"""统一配置：环境变量 > data/config.json > 默认值。"""

from __future__ import annotations

import json
import os

from lib import apppaths

HERE = apppaths.app_dir()
CONFIG_FILE = os.path.join(HERE, "data", "config.json")

DEFAULTS = {
    "hub_port": 8897,
    "hub_url": "http://127.0.0.1:8897",
    "tts_gain": 1.8,
    "events_file": os.path.join(HERE, "data", "events.jsonl"),
    "data_dir": os.path.join(HERE, "data"),
    "netease_api": "http://127.0.0.1:3003",
    "chorus_mw": "http://127.0.0.1:3333",
    # 翻唱产物目录：留空就按「设置 → 依赖路径」里的翻唱目录推出来（不写死盘符）
    "chorus_output_dir": "",
    # 留空＝还没配；纯净部署不能带作者的房间号，否则别人一开播就连到我的直播间
    "douyin_room_id": "",
    "live_source": "douyin",   # douyin / bilibili
    "live_mode": "douyin",     # douyin / bilibili / both
    "bilibili_room": 0,
    "log_file": os.path.join(HERE, "data", "hub.log"),
    "mic_enable": True,  # 麦克风监听：主播说话 → 本地流式识别 → 交给适配器
    "mic_vad_threshold": 0.5,  # VAD 灵敏度（参考语音插件 0.5），越低越容易把噪声判成说话
    "mic_vad_min_speech": 0.15,  # VAD 认一句话最短时长
    "mic_level": 0.0025,  # 电平超过这个就算在说话（降噪麦克风，可以调低）
    "mic_merge": 0.9,  # 切完句再等多久合并，越小越实时
    "mic_silence": 0.25,  # 停顿多久算一句说完（0.4→0.25：语音回复少等 150ms）
    "mic_preroll": 0.5,  # 开口前留多少秒，防止吞字
    "desktop_enable": True,  # 听电脑自己的声音（回环），只当背景，不冒充主播
    # 记账采集要读 AstrBot 的用量表（只读），路径跟着用户走，不写死盘符
    "astrbot_db": os.path.join(os.path.expanduser("~"), "data", "data_v4.db"),
}

ENV_MAP = {
    "hub_port": "PYMSS_HUB_PORT",
    "events_file": "PYMSS_EVENTS_FILE",
    "data_dir": "PYMSS_DATA_DIR",
    "netease_api": "PYMSS_NETEASE_API",
    "chorus_mw": "PYMSS_CHORUS_MW",
    "douyin_room_id": "PYMSS_ROOM_ID",
    "log_file": "PYMSS_LOG_FILE",
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8-sig") as handle:
            cfg.update(json.load(handle))
    except Exception:
        pass
    for key, env in ENV_MAP.items():
        value = os.environ.get(env)
        if value:
            cfg[key] = int(value) if key == "hub_port" else value
    return cfg


def save(patch: dict) -> dict:
    """把改动写回 data/config.json（只合并不覆盖，默认值不落盘）。"""
    current = {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8-sig") as handle:
            current = json.load(handle) or {}
    except Exception:
        current = {}
    if not isinstance(current, dict):
        current = {}
    current.update(patch or {})
    os.makedirs(os.path.dirname(CONFIG_FILE), exist_ok=True)
    with open(CONFIG_FILE, "w", encoding="utf-8") as handle:
        json.dump(current, handle, ensure_ascii=False, indent=2)
    return load()

