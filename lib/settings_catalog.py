"""设置界面的唯一目录：只描述呈现，不保存用户取值。"""
from __future__ import annotations

SECTIONS = (
    {"id": "live", "title": "开播与互动", "hint": "直播源、弹幕、点歌和欢迎"},
    {"id": "reply", "title": "回复与模型", "hint": "回复方式、节奏、模型和语音输出"},
    {"id": "input", "title": "声音与识别", "hint": "麦克风、电脑声音和屏幕"},
    {"id": "context", "title": "上下文与记忆", "hint": "决定给模型多少现场信息"},
    {"id": "accounts", "title": "账号与依赖", "hint": "登录、密钥和安装路径"},
    {"id": "system", "title": "系统与界面", "hint": "启动、悬浮窗、记账和更新"},
)

GROUPS = (
    {"section": "live", "title": "直播接入与通知", "hint": "先接好直播间，再决定要不要通知 QQ 群。",
     "keys": ("account.live_notice_group", "account.live_notice_text")},
    {"section": "live", "title": "互动与点歌", "hint": "控制欢迎、感谢和点歌规则。",
     "keys": ("live.welcome", "live.gift", "live.follow", "song.require_gift",
              "song.moderator_free", "song.cost", "gift.thanks_voice", "danmaku.song_direct")},
    {"section": "reply", "title": "回复方式与模型", "hint": "选择提供商即使用它的完整连接；独立接口请选择自定义连接。",
     "keys": ("llm.chat_provider", "llm.base_url", "llm.api_key", "llm.model",
              "voice.direct", "voice.direct_provider", "voice.direct_web",
              "voice.direct_tools", "danmaku.direct")},
    {"section": "reply", "title": "回复节奏", "hint": "频率同时影响上下文和回复句数；主动发言开关、间隔和句数只有这一套，间隔 0 暂停全部。",
     "keys": ("chat.recall", "chat.frequency", "chat.auto_frequency", "chat.min_gap",
              "danmaku.reply_per_minute", "mic.reply_all", "mic.reply_per_minute",
              "mic.reply_cooldown", "mic.reply_cap", "mic.burst_silence", "mic.max_span")},
    {"section": "reply", "title": "声音输出", "hint": "调整语音、翻唱和缓存，不改变识别参数。",
     "keys": ("voice.reply", "voice.gain", "voice.rvc_enabled", "voice.cache_limit_mb")},
    {"section": "input", "title": "麦克风与识别", "hint": "选择识别方式和服务，再调节断句快慢。",
     "keys": ("mic.enabled", "mic.device", "voice.asr_mode", "voice.asr_vendor",
              "voice.asr_service", "voice.latency_profile", "voice.mic_silence",
              "voice.mic_merge", "voice.mic_vad_threshold", "voice.mic_vad_min_speech")},
    {"section": "input", "title": "电脑声音", "hint": "选择系统声音或应用；识别只使用这里选择的厂商和服务。",
     "keys": ("desktop.enabled", "desktop.app", "desktop.asr_vendor", "desktop.asr_service",
              "desktop.stt_vad_silence", "desktop.stt_max_speak", "desktop.stt_end_window")},
    {"section": "input", "title": "屏幕与视觉", "hint": "只有开启后才截屏；视觉模型与对话模型分开。",
     "keys": ("screen.enabled", "screen.interval", "screen.commentary_interval",
              "commentary.enabled", "vision.provider", "account.vision_base",
              "account.vision_key", "account.vision_model")},
    {"section": "context", "title": "上下文拼接", "hint": "频率和上下文互相联动；手动改细项会切到自定义。",
     "keys": ("voice.context_profile", "voice.direct_context", "live.context_minutes",
              "live.danmaku_count", "live.danmaku_chars", "live.screen_chars", "live.total_chars")},
    {"section": "accounts", "title": "账号与密钥", "hint": "登录状态在这里查看；密钥只保存在本机。",
     "keys": ()},
    {"section": "accounts", "title": "依赖与程序路径", "hint": "换机器或外装依赖时修改；相关服务下次重启后使用新路径。",
     "keys": ("path.tts_dir", "path.netease_dir", "path.chorus_dir", "path.rvc_dir",
              "path.snowluma_dir", "path.astrbot_exe", "path.python", "path.douyin_vendor",
              "path.astrbot_root", "path.pet_dir", "path.douyin_app", "path.bilibili_app",
              "path.obs_exe")},
    {"section": "system", "title": "启动与界面", "hint": "悬浮窗保存即切换；启动项在下次启动时生效。",
     "keys": ("ui.float_player", "ui.float_lyrics_only", "ui.float_chat_mic",
              "ui.float_chat_live",
              "billing.bubble", "start.auto_services", "start.show_windows")},
)


def visible_keys() -> tuple[str, ...]:
    return tuple(key for group in GROUPS for key in group["keys"])


def group_for(key: str) -> dict | None:
    return next((group for group in GROUPS if key in group["keys"]), None)


def section_for(key: str) -> dict | None:
    group = group_for(key)
    if group is None:
        return None
    return next(section for section in SECTIONS if section["id"] == group["section"])
