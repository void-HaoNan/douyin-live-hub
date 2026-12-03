"""回复性能的唯一有效状态：频率、上下文、回复句数和主动发言间隔。"""
from __future__ import annotations

FREQUENCY_CONTEXT = {"quiet": "minimal", "normal": "balanced", "chatty": "full"}
SENTENCE_LIMITS = {"quiet": 1, "normal": 3, "chatty": 4}
FREQUENCY_LABELS = {"quiet": "安静", "normal": "正常", "chatty": "爱说"}
CONTEXT_LABELS = {"minimal": "精简", "balanced": "标准", "full": "完整", "custom": "自定义"}


def effective(values: dict | None = None) -> dict:
    from lib import settings, speech_pace

    data = settings.all() | (values or {})
    automatic = bool(data.get("chat.auto_frequency"))
    level = (speech_pace.level() if values is None else speech_pace.auto_level()) if automatic \
        else str(data.get("chat.frequency") or speech_pace.DEFAULT)
    if level not in speech_pace.FACTORS:
        level = speech_pace.DEFAULT
    profile = FREQUENCY_CONTEXT[level] if automatic else str(data.get("voice.context_profile") or "balanced")
    context = dict(settings.CONTEXT_PROFILES.get(profile)
                   or {key: data.get(key) for key in settings.CONTEXT_DERIVED_KEYS})
    gap = max(0.0, float(data.get("chat.min_gap") or 0)) * speech_pace.FACTORS[level]
    recall = bool(data.get("chat.recall"))
    return {"frequency": level, "automatic": automatic, "context_profile": profile,
            "context": context, "recall": recall, "enabled": bool(recall and gap > 0),
            "active_gap": gap,
            "sentence_limit": SENTENCE_LIMITS[level],
            "danmaku_per_minute": int(data.get("danmaku.reply_per_minute") or 0),
            "mic_per_minute": int(data.get("mic.reply_per_minute") or 0),
            "mic_cooldown": float(data.get("mic.reply_cooldown") or 0),
            "burst_silence": float(data.get("mic.burst_silence") or 0),
            "max_span": float(data.get("mic.max_span") or 0)}


def enabled(values: dict | None = None) -> bool:
    """主动发言是否允许：开关打开，且最终 active_gap 大于 0。"""
    return bool(effective(values)["enabled"])


def coupled_changes(key: str, value, values: dict) -> dict:
    """计算与当前编辑联动的值；调用方统一校验并一次保存。"""
    from lib import settings

    if values.get("chat.auto_frequency"):
        return {}
    if key == "chat.frequency" and value in FREQUENCY_CONTEXT:
        profile = FREQUENCY_CONTEXT[value]
        return {"voice.context_profile": profile, **settings.CONTEXT_PROFILES[profile]}
    inverse = {profile: level for level, profile in FREQUENCY_CONTEXT.items()}
    if key == "voice.context_profile" and value in inverse:
        return {"chat.frequency": inverse[value]}
    return {}


def describe(values: dict | None = None) -> str:
    """展示实际生效的节奏、开关、最终间隔、句数与上下文，不复制一份固定数字。"""
    state = effective(values)
    context = state["context"]
    frequency = FREQUENCY_LABELS[state["frequency"]]
    if state["automatic"]:
        frequency = "自动 · 当前" + frequency
    profile = CONTEXT_LABELS.get(state["context_profile"], "自定义")
    switch = "主动发言开" if state["enabled"] else "主动发言关"
    return (f"{frequency} · {profile}上下文 · 回复最多 {state['sentence_limit']} 句；"
            f"{switch} · 主动间隔 {state['active_gap']:g} 秒；"
            f"弹幕 {state['danmaku_per_minute']} 条/分 · 麦克风 {state['mic_per_minute']} 条/分；"
            f"最近 {context.get('voice.direct_context')} 条 · 现场 {context.get('live.danmaku_count')} 条")
