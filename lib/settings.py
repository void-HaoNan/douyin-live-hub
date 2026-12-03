"""设置注册表：所有可配置项的唯一来源。

一个设置 = 一条 schema（键、类型、默认值、归属界面、生效方式）+ 一个值。
界面只是读写它，不再各自维护默认值和文件；新增设置只改 SCHEMA 一处。

存储：data/settings.json（只存改过的值，读的时候和默认值合并）。
老的单开关 JSON（reply_mode.json 等）已经不再是状态存储，只留作一次性导入的备用接口，
见 import_legacy()；这些文件不再被写入，全部消费方都改成 settings.get()。

用法：
    from lib import settings
    settings.get("screen.interval")          # 读
    settings.set("screen.interval", 5.0)     # 写（立即落盘）
    settings.all()                           # 全部合并后的值（界面用）
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time

from lib import apppaths

HERE = apppaths.app_dir()
DATA_DIR = os.path.join(HERE, "data")
FILE = os.path.join(DATA_DIR, "settings.json")
_LOCK = threading.Lock()
_LOCK_FILE = FILE + ".lock"

# 老文件只读、只用于「注册表里还没有这个键」时的一次性导入（备用接口）。
# 这里删掉一行不会有副作用：文件一般也早就不存在了；留着是给旧备份/新机器兜底。
LEGACY: dict[str, tuple[str, str]] = {
    "voice.reply": ("reply_mode.json", "voice"),
    "mic.enabled": ("mic_enable.json", "enabled"),
    "desktop.enabled": ("desktop_enable.json", "on"),
    "screen.enabled": ("screen_vision_enabled.json", "on"),
    "commentary.enabled": ("commentary_on.json", "on"),
    "mic.reply_all": ("mic_reply_all.json", "all"),
}

# 语音延迟档位：界面上只露这一个选择，具体参数由档位统一写进去，用户不用调细节。
# 数字来自 2026-11-11 实测（同一台机器、同一批真实语音）：
#   识别 腾讯 337ms / 小米 736ms / 豆包 965ms（改轮询前）；静音 0.5 秒断句；
#   TTS 首包 0.36–1.18 秒（跟首句字数走）；中台→插件 relay 0.21 秒。
#   【档位】    识别服务      句末停顿  合并等待  攒停顿  冷却    预计说完→出声
#   low        0.5       0.2       1.0     2.0     2.5–3 秒
#   balanced   0.5       0.2       1.5     3.0     3–4 秒
#   accurate   0.6       0.4       2.5     4.0     4.5–5.5 秒
# 档位只管断句/合并/节奏；识别服务由 voice.asr_vendor 和 voice.asr_service 决定
# （2026-11-11 用户反馈：收进档位后界面上彻底没有选择入口了）。
PROFILES: dict[str, dict] = {
    "low": {"voice.mic_silence": 0.22, "voice.mic_merge": 0.2,
            "mic.burst_silence": 1.0, "mic.reply_cooldown": 2.0},
    "balanced": {"voice.mic_silence": 0.30, "voice.mic_merge": 0.2,
                 "mic.burst_silence": 1.5, "mic.reply_cooldown": 3.0},
    "accurate": {"voice.mic_silence": 0.50, "voice.mic_merge": 0.4,
                 "mic.burst_silence": 2.5, "mic.reply_cooldown": 4.0},
}

CONTEXT_PROFILES: dict[str, dict] = {
    "minimal": {"voice.direct_context": 8, "live.danmaku_count": 4,
                "live.danmaku_chars": 40, "live.screen_chars": 24,
                "live.total_chars": 220, "live.context_minutes": 0},
    "balanced": {"voice.direct_context": 20, "live.danmaku_count": 8,
                 "live.danmaku_chars": 60, "live.screen_chars": 40,
                 "live.total_chars": 480, "live.context_minutes": 5},
    "full": {"voice.direct_context": 40, "live.danmaku_count": 16,
             "live.danmaku_chars": 100, "live.screen_chars": 80,
             "live.total_chars": 900, "live.context_minutes": 3},
}
CONTEXT_DERIVED_KEYS = tuple(next(iter(CONTEXT_PROFILES.values())).keys())
LATENCY_DERIVED_KEYS = tuple({key for values in PROFILES.values() for key in values})


def apply_context_profile(name: str) -> dict:
    return dict(CONTEXT_PROFILES.get(str(name) or {}) or {})


#: 三档的说明文案：写进对话框，用户看这一条就知道快慢和代价（识别服务另选，不在这里换）。
PROFILE_TEXT: dict[str, str] = {
    "low": ("最快出声，约 2.4–2.8 秒：你说完停 0.22 秒就断句，不再多等。"
            "代价：一句话中间停顿久一点，可能被拆成两次回。"),
    "balanced": ("默认，约 3–4 秒：说完停 0.3 秒断句，再等 1.5 秒确认你不再接着说；"
                 "被拆开的句子会合并回一条。"),
    "accurate": ("最准，约 4.5–5.5 秒：说完停 0.5 秒、再等 2.5 秒确认，"
                 "一句话最不容易被拆两半；配识别率高的服务效果更好。"),
}

#: 对话框里档位下面的固定说明：告诉用户细项去哪了，别以为功能丢了。
def apply_profile(name: str) -> dict:
    """把某一档的具体参数算出来；名字不认识就返回空字典，不动任何值。"""
    return dict(PROFILES.get(str(name)) or {})


# location: panel（主界面）/ dialog（设置对话框）
# apply: hot（立即生效）/ restart（重启服务生效）/ next（下次合成等下一次动作）
SCHEMA: dict[str, dict] = {
    # ---- 面板：桌宠 ----
    "voice.reply": {"type": bool, "default": True, "location": "panel",
                    "group": "桌宠设置", "label": "语音回复", "apply": "hot"},
    "mic.enabled": {"type": bool, "default": True, "location": "panel",
                    "group": "桌宠设置", "label": "读麦克风", "apply": "hot"},
    "desktop.enabled": {"type": bool, "default": False, "location": "panel",
                        "group": "桌宠设置", "label": "电脑声音", "apply": "hot"},
    "screen.enabled": {"type": bool, "default": False, "location": "panel",
                       "group": "桌宠设置", "label": "屏幕识别", "apply": "hot"},
    "mic.reply_all": {"type": bool, "default": True, "location": "panel",
                      "group": "桌宠设置", "label": "全部回复", "apply": "hot"},
    "commentary.enabled": {"type": bool, "default": False, "location": "panel",
                           "group": "桌宠设置", "label": "游戏解说", "apply": "hot"},
    # ---- 面板：悬浮窗 ----
    "ui.float_player": {"type": bool, "default": True, "location": "panel",
                        "group": "悬浮窗", "label": "播放器悬浮", "apply": "hot"},
    "ui.float_lyrics_only": {"type": bool, "default": False, "location": "panel",
                             "group": "悬浮窗", "label": "只显示歌词", "apply": "hot",
                             "hint": "播放器悬浮只留当前歌词和译文，不显示封面、进度和排队；改完 1 秒内生效"},
    "ui.float_chat_mic": {"type": bool, "default": False, "location": "panel",
                          "group": "悬浮窗", "label": "我的对话悬浮", "apply": "hot"},
    "ui.float_chat_live": {"type": bool, "default": False, "location": "panel",
                           "group": "悬浮窗", "label": "观众的对话悬浮", "apply": "hot"},
    # ---- 设置：屏幕识别 ----
    "screen.interval": {"type": float, "default": 8.0, "location": "dialog",
                        "group": "直播与开播", "label": "普通识别间隔", "apply": "restart",
                        "unit": "秒"},
    "screen.commentary_interval": {"type": float, "default": 3.0, "location": "dialog",
                                   "group": "直播与开播", "label": "解说采样间隔", "unit": "秒", "apply": "restart"},
    # ---- 设置：互动与经济 ----
    # 2026-11-12：这 7 项原来散在 live_toggles.json / live_settings.json / economy.json，
    # 控制台写、插件读；合并进注册表后只留这一份，那三个文件已删除。
    "live.welcome": {"type": bool, "default": True, "location": "dialog",
                     "group": "互动与经济", "label": "进场欢迎", "apply": "hot"},
    "live.gift": {"type": bool, "default": False, "location": "dialog",
                  "group": "互动与经济", "label": "礼物感谢", "apply": "hot"},
    "live.follow": {"type": bool, "default": True, "location": "dialog",
                    "group": "互动与经济", "label": "关注感谢", "apply": "hot"},
    "song.require_gift": {"type": bool, "default": False, "location": "dialog",
                          "group": "互动与经济", "label": "唱歌礼物", "apply": "hot"},
    "song.moderator_free": {"type": bool, "default": True, "location": "dialog",
                            "group": "互动与经济", "label": "房管唱歌免费", "apply": "hot"},
    "song.cost": {"type": int, "default": 20, "location": "dialog",
                  "group": "互动与经济", "label": "唱歌费用", "unit": "最小礼物单位", "apply": "hot"},
    "gift.thanks_voice": {"type": bool, "default": True, "location": "dialog",
                          "group": "互动与经济", "label": "礼物感谢发语音", "apply": "hot"},
    # ---- 设置：语音 ----
    "voice.direct": {"type": bool, "default": True, "location": "dialog",
                     "group": "语音直连", "label": "语音直连", "apply": "hot"},
    # 语音直连选哪个提供商：AstrBot 开了 provider_pool=["*"] 时，池子里的都能选；
    # 换提供商要连 base/key 一起换，所以这里选的是「提供商」，不是光填模型名。
    "voice.direct_provider": {"type": str, "default": "", "location": "dialog",
                              "group": "模型总览", "label": "语音直连模型",
                              "apply": "hot",
                              "hint": "语音回复用哪个模型的提供商；默认跟文字聊天一致",
                              "choices": [("", "跟文字聊天（默认）")]},
    "voice.context_profile": {"type": str, "default": "balanced", "location": "dialog",
                              "group": "上下文", "label": "上下文拼接模式", "apply": "hot",
                              "hint": "精简省 token；标准保持默认；完整带更多对话和现场；自定义手动调细项",
                              "choices": [("minimal", "精简（更快更省）"),
                                          ("balanced", "标准（默认）"),
                                          ("full", "完整（更多上下文）"),
                                          ("custom", "自定义")]},
    "voice.direct_context": {"type": int, "default": 20, "location": "dialog",
                             "hint": "现在：最近 20 条对话（弹幕、麦克风、我的回复都算）。"
                                     "调大接话更连贯，token 更贵；调小省 token，容易接不上上一句",
                             "group": "上下文", "label": "对话历史 · 最近几条", "unit": "条", "apply": "hot"},
    "danmaku.direct": {"type": bool, "default": True, "location": "dialog",
                       "group": "上下文", "label": "弹幕走直连（更快）",
                       "hint": "开启后弹幕不经 AstrBot，首 token 从约 5 秒降到约 0.5 秒；"
                               "需要 AstrBot 的记忆/插件能力时关掉",
                       "apply": "hot"},
    "live.context_minutes": {"type": int, "default": 5, "location": "dialog",
                             "hint": "每几分钟把刚才的对话压成一句小结；0 表示不压",
                             "group": "上下文", "label": "上下文小结间隔", "unit": "分钟", "apply": "hot"},
    "voice.direct_web": {"type": bool, "default": True, "location": "dialog",
                         "group": "语音直连", "label": "允许联网", "apply": "hot"},
    "voice.direct_tools": {"type": bool, "default": True, "location": "dialog",
                           "group": "语音直连", "label": "允许调工具", "apply": "hot"},
    # 选择提供商就使用它的完整连接；只有显式 custom 才读取下面的手填三项。
    "llm.chat_provider": {"type": str, "default": "", "location": "dialog",
                          "group": "模型与直连", "label": "文字聊天模型", "apply": "hot",
                          "hint": "选择提供商或跟随 AstrBot；需要独立连接时选“自定义连接”",
                          "choices": [("", "跟 AstrBot 当前默认"), ("custom", "自定义连接")]},
    "vision.provider": {"type": str, "default": "", "location": "dialog",
                        "group": "高级配置", "label": "识图模型（AstrBot）", "apply": "hot",
                        "hint": "需要它看屏幕时用；装了 AstrBot 就从它那里选",
                        "choices": [("", "跟 AstrBot 当前默认")]},
    # 只有明确选择“自定义连接”才显示并使用这三项。
    "llm.base_url": {"type": str, "default": "", "location": "dialog",
                     "group": "高级配置", "label": "自定义接口地址",
                     "hint": "仅在自定义连接模式使用；填写兼容 OpenAI 的 http(s) 接口地址",
                     "apply": "hot"},
    "llm.api_key": {"type": str, "default": "", "location": "dialog",
                    "group": "高级配置", "label": "自定义 API Key",
                    "hint": "仅在自定义连接模式使用；与接口地址、模型名一起填写",
                    "apply": "hot", "secret": True},
    "llm.model": {"type": str, "default": "", "location": "dialog",
                  "group": "高级配置", "label": "自定义模型名",
                  "hint": "填写该自定义连接实际可用的模型，不影响提供商模式下选择的模型", "apply": "hot"},
    # ---- 设置：记账 ----
    "billing.bubble": {"type": bool, "default": True, "location": "dialog",
                       "group": "记账", "label": "每轮弹气泡", "apply": "hot"},
    # ---- 设置：账号与密钥（首次运行由用户填写，程序自动同步给各模块） ----
    "account.netease_cookie": {"type": str, "default": "", "location": "account",
                               "group": "账号与密钥", "label": "网易云 MUSIC_U",
                               "hint": "浏览器登录 music.163.com 后，从 Cookie 里复制 MUSIC_U 的值",
                               "apply": "restart", "secret": True},
    "account.vision_key": {"type": str, "default": "", "location": "dialog",
                           "group": "账号与密钥", "label": "识图 API Key（自填）",
                           "hint": "硅基流动或智谱的 key，留空则用内置免费档",
                           "apply": "restart", "secret": True},
    # 2026-11-15：抖音直播 cookie 的**文本输入框已删除**（用户反馈重复）。
    # 现在只有一条入口：设置 →「弹幕采集」→「上传 Cookie」按钮（走 /capture/login，
    # 中台那边解析 JSON / k=v 三种格式、验真后写 data/douyin_cookie.json 并重启采集）。
    # 旧的 capture.douyin_cookie 键连同保存时的落盘分支一起去掉了，别再往这里加回来：
    # 同一件事两个入口，用户分不清哪个算数（2026-11-15 用户原话：登录设置出现了重复）。
    # 语音延迟档位：界面上只给这一个选择；写它的时候派生参数一起写（见 set()）
    "voice.latency_profile": {"type": str, "default": "balanced", "location": "dialog",
                              "group": "语音识别", "label": "语音延迟档位",
                              "apply": "hot",
                              "hint": "低延迟约 2.5–3 秒出声；平衡约 3–4 秒；高识别率约 4.5–5.5 秒",
                              "choices": [("low", "低延迟（最快出声）"),
                                          ("balanced", "平衡（默认）"),
                                          ("accurate", "高识别率（更慢但更准）"),
                                          ("custom", "自定义")]},
    # 2026-11-14 用户要求：设置里必须能选「模式 → 厂商 → 服务」三层，
    # 每个厂商只认一套密钥；服务异常就把厂商的错误原样提示出来，用户自己换密钥。
    "voice.asr_mode": {"type": str, "default": "stream", "location": "dialog",
                       "group": "麦克风识别", "label": "识别模式", "apply": "restart",
                       "hint": "录音文件转写：整段识别，适合文件；"
                               "实时语音识别：边推边出字，喊话延迟最低",
                       "choices": [("stream", "实时语音识别"),
                                   ("file", "录音文件转写")]},
    "voice.asr_vendor": {"type": str, "default": "xunfei", "location": "dialog",
                         "group": "语音识别", "label": "提供商", "apply": "restart",
                         "hint": "一个厂商只用一套密钥；换厂商要确认密钥是这家的",
                         "choices": [("", "跟随 AstrBot 提供商"), ("xunfei", "讯飞"),
                                     ("doubao", "豆包"), ("tencent", "腾讯")]},
    # 2026-11-14 用户要求：电脑声音单独一组，模式固定流式，只选提供商 + 服务
    "desktop.asr_vendor": {"type": str, "default": "doubao", "location": "dialog",
                           "group": "电脑声音识别", "label": "提供商",
                           "apply": "restart",
                           "hint": "电脑声音只能用流式；讯飞选 RTASR，断句由服务端决定",
                           "choices": [("doubao", "豆包"), ("tencent", "腾讯"),
                                       ("xunfei", "讯飞")]},
    "desktop.asr_service": {"type": str, "default": "auto", "location": "dialog",
                            "group": "电脑声音识别", "label": "识别服务",
                            "apply": "restart",
                            "hint": "自动 = 按优先级；未接入服务不可选",
                            "choices": [("auto", "自动（按优先级）")]},
    "voice.asr_service": {"type": str, "default": "auto", "location": "dialog",
                          "group": "麦克风识别", "label": "识别服务", "apply": "restart",
                          "hint": "自动 = 按优先级依次尝试（大模型优先，额度不足自动降级）；"
                                  "选具体服务就只用它，失败也不会偷偷换",
                          "choices": [("auto", "自动（按优先级）")]},
    "voice.mic_silence": {"type": float, "default": 0.25, "location": "dialog",
                          "group": "语音识别", "label": "切分 · 静音多久切一段",
                          "hint": "说完后停多久算一句；调小反应更快，太小会把一句话切碎",
                          "apply": "restart", "unit": "秒"},
    "voice.mic_merge": {"type": float, "default": 0.9, "location": "dialog",
                        "group": "语音识别", "label": "切分 · 相邻片段合并等待",
                        "hint": "同一句里换气、停顿多久还算一句话；调小更干脆",
                        "apply": "restart", "unit": "秒"},
    "voice.mic_vad_threshold": {"type": float, "default": 0.5, "location": "dialog",
                                "group": "语音识别", "label": "切分 · 断句灵敏度",
                                "hint": "越高越不容易被环境噪音打断；调太高会漏掉小声说话",
                                "apply": "restart"},
    "voice.mic_vad_min_speech": {"type": float, "default": 0.15, "location": "dialog",
                                 "group": "语音识别", "label": "切分 · 最短说话时长",
                                 "hint": "比这更短的声音当成噪音丢掉",
                                 "apply": "restart", "unit": "秒"},
    "voice.rvc_enabled": {"type": bool, "default": True, "location": "dialog",
                          "group": "语音识别", "label": "RVC 变声",
                          "hint": "关掉就不启动 RVC（省显卡，唱歌直接放原声）；电脑性能好可以一直开着",
                          "apply": "restart"},
    "voice.cache_limit_mb": {"type": int, "default": 300, "location": "dialog",
                             "group": "高级配置", "label": "歌曲缓存上限",
                             "hint": "超过就自动删旧的；0 表示不缓存",
                             "apply": "hot", "unit": "MB"},
    "voice.gain": {"type": float, "default": 2.2, "location": "dialog",
                   "group": "高级配置", "label": "语音音量",
                   "hint": "越大越响；2.0 大约是原声的两倍",
                   "apply": "hot", "unit": "倍"},
    "account.vision_base": {"type": str, "default": "https://api.siliconflow.cn/v1",
                            "location": "dialog", "group": "账号与密钥",
                            "label": "识图接口地址（自填）", "apply": "restart"},
    "account.vision_model": {"type": str, "default": "Qwen/Qwen3-VL-8B-Instruct",
                             "location": "dialog", "group": "账号与密钥",
                             "label": "识图模型名（自填）", "apply": "restart"},
    "account.live_notice_group": {"type": str, "default": "", "location": "account",
                                  "group": "账号与密钥", "label": "开播通知群号",
                                  "hint": "开播通知发到哪个群；留空就不发",
                                  "apply": "restart"},
    "account.live_notice_text": {"type": str, "default": "开播啦，快来直播间玩～",
                                 "location": "account", "group": "账号与密钥",
                                 "label": "开播通知内容",
                                 "hint": "点「启动直播」时，QQ 机器人会在上面那些群 @全体 发这句话；留空则不发",
                                 "apply": "restart"},
    # ---- 设置：依赖安装路径（换机器只改这里；留空=这台机没装，服务显示「未设置」） ----
    "path.tts_dir": {"type": str, "default": "", "location": "path",
                     "group": "路径", "label": "语音合成目录",
                     "hint": "GPT-SoVITS 根目录，下面要有 env/python.exe；没装就留空", "apply": "restart"},
    "path.netease_dir": {"type": str, "default": "",
                         "location": "path", "group": "路径", "label": "网易云接口目录",
                         "hint": "有 start.ps1 的目录；没装就留空", "apply": "restart"},
    "path.chorus_dir": {"type": str, "default": "",
                        "location": "path", "group": "路径", "label": "翻唱中间层目录",
                        "hint": "有 scripts\\start.ps1 的目录；3333 平时由 AstrBot 插件托管；没装就留空",
                        "apply": "restart"},
    "path.rvc_dir": {"type": str, "default": "",
                     "location": "path", "group": "路径", "label": "RVC 变声目录",
                     "hint": "有 runtime/python.exe 的目录；没装就留空", "apply": "restart"},
    "path.snowluma_dir": {"type": str, "default": "",
                          "location": "path", "group": "路径", "label": "SnowLuma 目录",
                          "hint": "QQ 端程序目录；没装就留空", "apply": "restart"},
    "path.astrbot_exe": {"type": str, "default": "",
                         "location": "path", "group": "路径", "label": "AstrBot 程序",
                         "hint": "AstrBot 主程序；留空自动找 %USERPROFILE%\\.local\\bin\\astrbot.exe",
                         "apply": "restart"},
    "path.python": {"type": str, "default": "", "location": "path", "group": "路径",
                    "label": "服务用 Python", "apply": "restart",
                    "hint": "打包版拉起服务用它；留空自动找 PATH 里的 python.exe"},
    "path.douyin_vendor": {"type": str, "default": "", "location": "path", "group": "路径",
                           "label": "抖音采集库", "apply": "restart",
                           "hint": "DouyinLiveWebFetcher 目录（里面有 liveMan.py）；"
                                   "留空则找项目上一级的 _vendor/"},
    "path.astrbot_root": {"type": str, "default": "", "location": "path", "group": "路径",
                          "label": "AstrBot 根目录", "apply": "restart",
                          "hint": "有 config/ 和 plugins/ 的那个目录；"
                                  "留空自动找 %USERPROFILE%\\data"},
    "path.pet_dir": {"type": str, "default": "",
                     "location": "path", "group": "路径", "label": "桌宠目录",
                     "apply": "restart",
                     "hint": "能 python -m pet 的目录；没装就留空"},
    # 直播软件：B站/抖音都不开放第三方推流了，用户自己指定要启动的程序
    "path.douyin_app": {"type": str, "default": "", "location": "path", "group": "路径",
                        "label": "抖音直播伴侣", "apply": "hot",
                        "hint": "点「选择…」挑直播伴侣的 exe 或快捷方式"},
    "path.bilibili_app": {"type": str, "default": "", "location": "path", "group": "路径",
                          "label": "B站直播姬", "apply": "hot",
                          "hint": "点「选择…」挑哔哩哔哩直播姬的 exe 或快捷方式"},
    "path.obs_exe": {"type": str, "default": "", "location": "path", "group": "路径",
                     "label": "OBS 程序", "apply": "hot",
                     "hint": "点「选择…」挑 OBS 的 obs64.exe 或快捷方式"},
    "chat.recall": {"type": bool, "default": True, "location": "panel",
                    "group": "桌宠设置", "label": "主动发言", "hint": "开：没人说话时自己接话、挑梗；关：完全不说。间隔为 0 也会暂停全部", "apply": "hot"},
    "chat.frequency": {"type": str, "default": "quiet", "location": "panel",
                       "group": "桌宠设置", "label": "说话频率", "apply": "hot", "hint": "安静减少主动发言；正常保持标准；爱说更积极。自动调频开启时跟随实际活跃度", "choices": [("quiet", "安静"), ("normal", "正常"), ("chatty", "爱说")]},
    "chat.auto_frequency": {"type": bool, "default": False, "location": "dialog",
                            "group": "桌宠回复高级设置", "label": "说话调频", "apply": "hot",
                            "hint": "开：按弹幕多少自动切换爱说/正常/安静；关：用面板上的说话频率"},
    "chat.min_gap": {"type": int, "default": 45, "location": "dialog", "hint": "主动发言的最短间隔，最终值还会乘当前说话频率；0 表示暂停全部主动发言",
                     "group": "桌宠回复高级设置", "label": "主动发言间隔", "apply": "hot",
                     "unit": "秒"},
    "danmaku.reply_per_minute": {"type": int, "default": 12, "location": "dialog", "hint": "观众再多，一分钟也最多回这么多条，超出的会挑着回",
                                  "group": "桌宠回复高级设置", "label": "弹幕每分钟最多回", "apply": "hot",
                                  "unit": "条"},
    "danmaku.song_direct": {"type": bool, "default": True, "location": "dialog",
                            "group": "桌宠回复高级设置", "label": "弹幕点歌直接排队", "apply": "hot",
                            "hint": "开：观众发「点歌 晴天」直接进队列，模型只回话；关：弹幕不排歌"},
    "mic.reply_per_minute": {"type": int, "default": 6, "location": "dialog", "hint": "一分钟最多回这么多句；超出的攒着，等额度恢复再回",
                             "group": "回复节奏", "label": "节奏 · 每分钟最多回", "apply": "hot",
                             "unit": "条"},
    "mic.reply_cooldown": {"type": float, "default": 8.0, "location": "dialog", "hint": "说完一句至少等这么久再接下一句，免得抢话",
                           "group": "回复节奏", "label": "节奏 · 回复间隔", "apply": "hot",
                           "unit": "秒"},
    "mic.reply_cap": {"type": int, "default": 2, "location": "dialog", "hint": "最多攒这么多句没回；再多就合并成一句",
                      "group": "回复节奏", "label": "节奏 · 排队上限", "apply": "hot",
                      "unit": "条"},
    "desktop.app_path": {"type": str, "default": "", "location": "dialog",
                        "group": "音频设备", "label": "电脑声音应用路径",
                        "hint": "内部用：按 exe 完整路径精确匹配，同名程序也不会认错；不用手填",
                        "apply": "restart"},
    "desktop.app": {"type": str, "default": "", "location": "dialog",
                    "group": "音频设备", "label": "电脑声音应用",
                    "hint": "留空＝听系统全部声音；选一个程序（如 msedge）就只听它——"
                            "游戏/视频的声音会被单独采集，音乐和其它提示音不会混进来",
                    "apply": "restart"},
    "desktop.stt_vad_silence": {"type": int, "default": 600, "location": "dialog",
                                "group": "音频设备", "label": "断句静音",
                                "hint": "腾讯流式：静音多久算这句说完（毫秒）。调小更快出句，"
                                        "太小会把一句话切成两半；豆包不用这个",
                                "apply": "restart", "unit": "毫秒"},
    "desktop.stt_max_speak": {"type": int, "default": 8000, "location": "dialog",
                              "group": "音频设备", "label": "最长一句",
                              "hint": "腾讯流式：一直不停口时每这么久强制出一段（毫秒）。"
                                      "默认 8 秒，比厂商默认 30 秒出结果频繁得多",
                              "apply": "restart", "unit": "毫秒"},
    "desktop.stt_end_window": {"type": int, "default": 800, "location": "dialog",
                               "group": "音频设备", "label": "断句窗口",
                               "hint": "豆包流式：判断句末的窗口（毫秒），默认 800",
                               "apply": "restart", "unit": "毫秒"},
    "mic.device": {"type": str, "default": "", "location": "dialog",
                   "group": "麦克风设置", "label": "麦克风设备",
                   "hint": "留空用系统默认麦克风；插拔设备后重开一次「麦克风」开关生效",
                   "apply": "restart"},
    "mic.burst_silence": {"type": float, "default": 2.5, "location": "dialog", "hint": "停下来这么久，就当你这句说完了",
                          "group": "回复节奏", "label": "节奏 · 静音多久算说完", "apply": "hot",
                          "unit": "秒"},
    "mic.max_span": {"type": float, "default": 12.0, "location": "dialog", "hint": "一直说不停时，最多攒这么久就先回一次",
                     "group": "回复节奏", "label": "节奏 · 最长一句", "apply": "hot",
                     "unit": "秒"},
    # ---- 设置：启动 ----
    "start.auto_services": {"type": bool, "default": False, "location": "dialog",
                            "group": "启动", "label": "启动时自动拉起服务", "apply": "restart"},
    "start.show_windows": {"type": bool, "default": True, "location": "dialog",
                           "group": "启动", "label": "服务窗口（调试用）",
                           "hint": "关：启动服务不弹窗口，日志写 data/services；开：照旧开终端标签", 
                           "apply": "hot"},
}

_cache: dict = {"mtime": None, "data": {}}


class _ProcessLock:
    """跨进程写锁（Windows 用 msvcrt 文件锁）。

    为什么需要：中台、控制台、插件各自是进程，`set()` 是「读-改-写」，
    进程内的 threading.Lock 管不到别的进程。2026-11-08 实测两个进程同时写，
    临时文件互相覆盖，最后整份 settings.json 被写坏、再被覆盖成只剩一个键，
    路径/密钥/识别方案全丢。
    """

    def __enter__(self):
        self._handle = None
        try:
            os.makedirs(os.path.dirname(_LOCK_FILE), exist_ok=True)
            self._handle = open(_LOCK_FILE, "a+b")
            self._handle.seek(0)
            import msvcrt
            # 最多等 5 秒，拿不到就继续（宁可偶发覆盖，也不要卡死界面）
            deadline = time.time() + 5.0
            while True:
                try:
                    msvcrt.locking(self._handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.time() > deadline:
                        log_warning("设置写锁等待超时，本次不加锁继续写")
                        break
                    time.sleep(0.05)
        except Exception as error:  # noqa: BLE001 - 锁坏了不能挡住设置本身
            log_warning("设置文件锁不可用：" + str(error))
        return self

    def __exit__(self, *_exc):
        try:
            if self._handle is not None:
                self._handle.seek(0)
                import msvcrt
                msvcrt.locking(self._handle.fileno(), msvcrt.LK_UNLCK, 1)
                self._handle.close()
        except Exception:  # noqa: BLE001, S110 - 解锁失败随进程退出释放
            pass
        return False


def _read_file() -> dict | None:
    """严格读一次文件：返回 dict 表示读到，{} 表示确实没有，None 表示文件坏了。

    读坏的重试 3 次，避开另一个进程正在替换文件的瞬间。
    """
    for _ in range(3):
        try:
            with open(FILE, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            return data if isinstance(data, dict) else {}
        except FileNotFoundError:
            return {}
        except Exception:  # noqa: BLE001 - 可能是写了一半，再试一次
            time.sleep(0.06)
    return None


def _load() -> dict:
    try:
        mtime = os.path.getmtime(FILE)
    except OSError:
        return {}
    if _cache["mtime"] != mtime:
        data = _read_file()
        if data is None:
            # 文件坏了：保留上一份读到的，别把空字典当成真相
            log_warning("settings.json 读不出来，沿用上一次的缓存值")
            _cache["mtime"] = mtime
            return _cache["data"]
        _cache["data"] = data
        _cache["mtime"] = mtime
    return _cache["data"]


#: 随包自带的依赖在包内的相对位置；设置里没填时按这里推导。
#:
#: 2026-11-12 换机演练：新用户解包后 13 个 `path.*` 全是空串，中台能起来但
#: 桌宠、语音合成、网易云、AstrBot 一个都起不来。而桌宠、运行时、采集库本来
#: 就是随包发出去的，没理由再让用户手填绝对路径（填了换机器还会断）。
#:
#: 只放**能随包发**的；系统里装的（直播伴侣、OBS、直播姬）推导不了也不该推导。
BUNDLED_PATHS: dict[str, tuple[str, ...]] = {
    "path.pet_dir": ("_vendor", "dsh-pet"),
    "path.python": ("runtime", "python.exe"),
    "path.douyin_vendor": ("_vendor", "DouyinLiveWebFetcher"),
    "path.netease_dir": ("_deps", "netease-api"),
    "path.astrbot_exe": ("_deps", "uvbin", "astrbot.exe"),
    "path.chorus_dir": ("_deps", "chorus-mw"),
    "path.rvc_dir": ("_deps", "RVC"),
    "path.snowluma_dir": ("_deps", "SnowLuma"),
    "path.tts_dir": ("_deps", "GPT-SoVITS"),
}


def bundled_path(key: str, root: str | None = None) -> str:
    """设置里没填时，按包内自带的相对位置推导；找不到就返回空串。

    **只认真实存在**的路径：推导不创造不存在的目录。把「没装」显示成
    「装了」比空着更难查——那正是 2026-11-11 那位用户踩的坑（识别器
    「就绪」但缺密钥）。
    """
    parts = BUNDLED_PATHS.get(key)
    if not parts:
        return ""
    base = HERE if root is None else root
    candidate = os.path.join(base, *parts)
    return candidate if os.path.exists(candidate) else ""


def ensure_bundled_paths() -> str:
    """把包内自带的可执行目录加进 PATH，返回加进去的目录（没加就空串）。

    现在只有 ffmpeg：库里到处是直接写 "ffmpeg"/"ffplay" 的调用
    （queue_svc / voice_player / hub），加 PATH 比逐个改调用点安全。
    模块导入时自动跑一次，因为设置模块在两端都最早被导入。
    """
    candidate = os.path.join(HERE, "_deps", "ffmpeg", "bin")
    if not os.path.isdir(candidate):
        return ""
    current = os.environ.get("PATH", "")
    if candidate in current.split(os.pathsep):
        return candidate
    os.environ["PATH"] = candidate + os.pathsep + current
    return candidate


def _coerce(key: str, value):
    spec = SCHEMA[key]
    kind = spec["type"]
    try:
        if kind is bool:
            if isinstance(value, str):
                return value.strip().lower() in ("1", "true", "on", "yes", "开")
            return bool(value)
        if kind is int:
            return int(value)
        if kind is float:
            return float(value)
        return str(value)
    except (TypeError, ValueError):
        return spec["default"]


# 导入即把包内 ffmpeg 加进 PATH（找不到就什么都不做）
ensure_bundled_paths()

def get(key: str, default=None):
    if key not in SCHEMA:
        raise KeyError(f"未注册的设置项：{key}")
    value = _load().get(key)
    if value is None:
        value = SCHEMA[key]["default"]
    else:
        value = _coerce(key, value)
    # 没填的随包依赖按包内位置推导（见 BUNDLED_PATHS）。放在 get() 一处，
    # 调用方（watchdog / 控制台路径卡 / tts_launch …）都不用改，也不会写盘。
    if value == "" and key in BUNDLED_PATHS:
        return bundled_path(key)
    return value


def rvc_enabled() -> bool:
    """RVC 变声开关：关掉就不启动 RVC（性能差的机器省显卡）。"""
    try:
        return bool(get("voice.rvc_enabled"))
    except Exception:  # noqa: BLE001 - 读不到按开处理
        return True


def log_value(key: str, value) -> str:
    """给日志用的值：密钥类只写「已设置/未设置」，明文绝不进日志。

    2026-11-09：设置保存把整份值打进 data/console.log，识图 key 和网易云 cookie
    明文落盘。判定只认 SCHEMA 的 secret 标记，以后新增密钥项不用再来改这里。
    """
    spec = SCHEMA.get(key) or {}
    if not spec.get("secret"):
        return str(value)
    return "已设置" if str(value or "").strip() else "未设置"


def log_warning(message: str) -> None:
    """注册表是底层模块，不引 logger 免得起循环；只往标准错误留一行。"""
    try:
        print("[settings] WARNING " + message, file=sys.stderr, flush=True)
    except (OSError, ValueError):
        return


def validated_value(key: str, value):
    if key not in SCHEMA:
        raise KeyError(f"未注册的设置项：{key}")
    value = _coerce(key, value)
    spec = SCHEMA[key]
    if spec["type"] in (int, float):
        low, high = spec.get("min"), spec.get("max")
        if low is not None and value < low or high is not None and value > high:
            raise ValueError(f"{spec.get('label') or key} 超出允许范围（{low}–{high}）")
    if key.endswith("_url") and value and not value.startswith(("http://", "https://")):
        raise ValueError(f"{spec.get('label') or key} 必须是 http(s) 地址")
    return value


def update_many(values: dict) -> list[str]:
    """校验全部改动，合并档位派生项后一次原子落盘；返回真实变化的键。"""
    updates = {key: validated_value(key, value) for key, value in values.items()}
    current = all()
    from lib import reply_performance

    effective_values = current | updates
    profile_explicit = "voice.context_profile" in updates
    profile = str(updates.get("voice.context_profile") or "")
    if profile_explicit:
        if profile == "custom":
            # 显式自定义：保留用户手改的每一项，不再按频率改写回完整档位。
            pass
        elif profile in CONTEXT_PROFILES:
            # 显式非自定义档位优先：写回档位细项，并反推说话频率。
            for key, value in apply_context_profile(profile).items():
                updates[key] = validated_value(key, value)
                effective_values[key] = value
            related = reply_performance.coupled_changes(
                "voice.context_profile", profile, effective_values)
            for key, value in related.items():
                updates[key] = validated_value(key, value)
                effective_values[key] = value
    elif "chat.frequency" in updates:
        related = reply_performance.coupled_changes(
            "chat.frequency", updates["chat.frequency"], effective_values)
        for key, value in related.items():
            updates[key] = validated_value(key, value)
            effective_values[key] = value
    elif any(key in CONTEXT_DERIVED_KEYS for key in updates):
        # 和 SettingsSession 一致：单独手改上下文细项就是自定义。
        updates["voice.context_profile"] = validated_value("voice.context_profile", "custom")
        effective_values["voice.context_profile"] = "custom"
    if "voice.latency_profile" in updates:
        for key, value in apply_profile(str(updates["voice.latency_profile"])).items():
            updates[key] = validated_value(key, value)
    changed = sorted(key for key, value in updates.items() if current.get(key) != value)
    if not changed and _read_file() is not None:
        return []
    with _LOCK, _ProcessLock():
        data = _read_file()
        if data is None:
            try:
                os.replace(FILE, FILE + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S"))
            except OSError:
                pass
            log_warning("settings.json 解析失败，已另存为 .corrupt-*，本次按缓存值重写")
            data = dict(_cache["data"])
        data.update(updates)
        os.makedirs(os.path.dirname(FILE), exist_ok=True)
        tmp = f"{FILE}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as handle:
            json.dump(data, handle, ensure_ascii=False, indent=2)
        os.replace(tmp, FILE)
        _cache["mtime"] = None
    return changed


def set(key: str, value) -> None:
    """写一项设置：只落 data/settings.json，老的单开关文件一概不碰。"""
    update_many({key: value})


def all() -> dict:
    """默认值 + 已保存值合并，给界面直接渲染。"""
    merged = {key: spec["default"] for key, spec in SCHEMA.items()}
    for key, value in _load().items():
        if key in SCHEMA:
            merged[key] = _coerce(key, value)
    return merged


def describe() -> list:
    """给界面生成控件用的清单：键、类型、分组、标签、归属、生效方式、单位。"""
    return [
        {"key": key, "type": spec["type"].__name__, "group": spec["group"],
         "label": spec["label"], "location": spec["location"], "apply": spec["apply"],
         "default": spec["default"], "unit": spec.get("unit", "")}
        for key, spec in SCHEMA.items()
    ]


def _read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - 迁移时文件缺失就跳过
        return {}


def import_legacy() -> dict:
    """一次性把老单开关文件的值搬进注册表：只读老文件，绝不写它。

    只在注册表里还没有这个键时导入（也就是第一次升级到注册表、或者换了台机器）。
    老文件本来就是状态存储，现在降级成备用接口——文件不在了也没关系，按默认值走。
    """
    for key, (name, field) in LEGACY.items():
        if key in _load():
            continue
        row = _read_json(os.path.join(DATA_DIR, name))
        if field in row:
            try:
                set(key, row[field])
            except Exception as error:  # noqa: BLE001 - 导入失败按默认值走，别拦住启动
                log_warning(f"导入老开关失败 {key}：{error}")
    return all()


# ---- 2026-11-13：上下文窗口与长度改为可配（以前写死在 live_context.py 顶部） ----
SCHEMA.update({
    "live.danmaku_count": {
        "type": int, "default": 8, "location": "dialog", "group": "上下文",
        "label": "现场弹幕 · 最近几条", "unit": "条",
        "hint": "现在：最近 3 分钟内最多 8 条弹幕，用来说明直播间在聊什么。"
                "这些弹幕也会进上面的对话历史，调大等于两处都变长",
        "apply": "hot"},
    "live.danmaku_chars": {
        "type": int, "default": 60, "location": "dialog", "group": "上下文",
        "label": "上下文 · 每条弹幕字数", "unit": "字", "hint": "超过就截断，默认 60",
        "apply": "hot"},
    "live.screen_chars": {
        "type": int, "default": 40, "location": "dialog", "group": "上下文",
        "label": "上下文 · 屏幕描述字数", "unit": "字", "hint": "默认 40，细节留给按需看屏",
        "apply": "hot"},
    "live.total_chars": {
        "type": int, "default": 480, "location": "dialog", "group": "上下文",
        "label": "上下文 · 总字数上限", "unit": "字", "hint": "超了按 声音→屏幕 退让，默认 480",
        "apply": "hot"},
})


#: 数值项的唯一范围与步长：步进器、手输校验和后台设置共用。
NUMERIC_BOUNDS = {
    "screen.interval": (2, 60, 0.5),
    "screen.commentary_interval": (2, 30, 0.5),
    "song.cost": (1, 1000, 1),
    "voice.direct_context": (1, 80, 1),
    "live.context_minutes": (0, 30, 1),
    "voice.mic_silence": (0.1, 3, 0.05),
    "voice.mic_merge": (0.1, 3, 0.05),
    "voice.mic_vad_threshold": (0.1, 0.95, 0.05),
    "voice.mic_vad_min_speech": (0.05, 1, 0.05),
    "voice.cache_limit_mb": (0, 4096, 10),
    "voice.gain": (0.5, 4, 0.1),
    "chat.min_gap": (0, 86400, 1),
    "danmaku.reply_per_minute": (1, 60, 1),
    "mic.reply_per_minute": (1, 30, 1),
    "mic.reply_cooldown": (0, 60, 0.1),
    "mic.reply_cap": (1, 10, 1),
    "desktop.stt_vad_silence": (240, 2000, 10),
    "desktop.stt_max_speak": (2000, 60000, 100),
    "desktop.stt_end_window": (300, 3000, 50),
    "mic.burst_silence": (0.5, 10, 0.1),
    "mic.max_span": (3, 60, 0.5),
    "live.danmaku_count": (1, 50, 1),
    "live.danmaku_chars": (10, 200, 1),
    "live.screen_chars": (0, 200, 1),
    "live.total_chars": (100, 2000, 1),
}
for _key, (_min, _max, _step) in NUMERIC_BOUNDS.items():
    SCHEMA[_key].update({"min": _min, "max": _max, "step": _step})
