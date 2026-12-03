"""点歌意图层：所有入口共用的一份判断，不再各写各的关键词。

- 明确动作来源（控制台/背景歌单/礼物/脚本）直接放行；
- 语音/模型/弹幕来源必须带原话，原话里得有点歌词，再从句子里取出歌名；
- 只做判断和取歌名，不碰队列。

2026-11-09（第 5.3 节第 3 步）改了三点，修的是实测日志里的拒绝：
1. 平台原文带「【直播间】」和「昵称：」前缀，原来整句以点歌词开头才算，
   真实的「大肥鱼，我要点歌无人之境[看]」全被 command-not-prefix 拒了；
   现在先洗掉装饰，再在句子里找点歌词（长词优先）。
2. 加了「像不像歌名」的检查（语气词开头、聊天词、长度），减少把聊天当点歌。
3. 调用方已经给出歌名时（插件用网易云/模型纠过错），只要求原话里有点歌词，
   不再用文本里猜出来的名字覆盖它，避免把《你的酒馆对我打了烊》这类歌名误杀。
"""
from __future__ import annotations

import re

ORIGINAL_COMMANDS = (
    "想听一首", "想听首", "想听", "听一首", "听一下", "听首",
    "点一首", "点首歌", "点个歌", "点歌", "点首", "点个",
    "放一首", "放首歌", "放一下", "放个", "放首",
    "来一首", "来首", "来一个", "来个", "播放",
)
COVER_COMMANDS = ("唱一首", "唱首歌", "唱一个", "唱首", "翻唱", "唱")
COMMANDS = ORIGINAL_COMMANDS + COVER_COMMANDS
QUERY_COMMANDS = (
    "我还剩几次唱歌", "还剩几次唱歌", "还有几次唱歌", "剩余唱歌次数",
    "唱歌剩余次数", "唱歌次数", "唱歌余额", "查询唱歌次数",
)
TRUSTED = ("console", "ambient", "gift", "script", "replay")
# 只有点歌词、没有歌名
GENERIC = ("首歌", "首", "歌", "一首", "一首歌", "个歌", "歌呗", "歌吧", "点歌", "唱歌")
# 歌名不会以这些字开头：多半是「唱得真好」「唱歌是不是…」这种聊天
_BAD_START = set("的得过了着把我你他她它歌听唱说是在有没有吗呢啊吧呀哦嗯个首")
# 聊天词：出现这些基本不是在点歌
_NOISE = ("是不是", "什么", "怎么", "为什么", "今天", "现在", "刚才", "正常",
          "声音", "一句", "两句", "听听", "知道", "不是", "可以", "需要", "觉得", "会不会")
_EDGE = " \u3000，,。.、！!？?~～…—-_=+*《》〈〉【】[]「」『』\"'“”‘’:：；;·"
_ROOM_TAG = re.compile(r"^【[^】]{1,16}】\s*")
_NAME_PREFIX = re.compile(r"^[^\s：:，,。！？!?（(]{1,20}[：:]\s*")
_EMOJI_TAG = re.compile(r"\[[^\[\]]{1,8}\]")
_PARTICLE_HEAD = re.compile(r"^(?:个|一首|一首歌)")
_PARTICLE_TAIL = re.compile(r"(?:的|吗|呢|啊|吧|呀|哦)$")
_SENTENCE_MARK = re.compile(r"[，。？！、,.?!；;：:]")
#: 歌名前面的填充词：帮我/给我/再/一下/两下/一遍/一首/个/首 …
# 只削**不会出现在歌名开头**的填充词：你/的/再/一个 这些一削就会
# 把《你的酒馆对我打了烊》《一个人》削坏（2026-11-14 实测过）。
_FILLER_HEAD = re.compile(
    r"^(?:麻烦你?|帮我|给我|请你|一下|两下|几下|一遍|一次)+")
#: 歌名后面的语气词：呗/吧/嘛/呀/啦/谢谢/行吗/可以不 …
_FILLER_TAIL = re.compile(
    r"(?:呗|吧|嘛|呀|啦|哦|喔|谢谢|谢了|行吗|好吗|可以不|好不好|怎么样|呗)+$")


def clean_song_name(name: str) -> str:
    """把「一下晴天」「起风了 谢谢」「Let Me Go》嘛」洗成干净歌名。

    只削两侧：中间的字一律不动（《你的酒馆对我打了烊》这种不能被切）。
    反复削 3 轮，处理「一下 那个 谢谢」这种叠着的。
    """
    value = _EMOJI_TAG.sub("", str(name or ""))
    value = value.strip(_EDGE).strip("《》 \u3000")
    value = re.sub(r"\s+", " ", value).strip()
    for _ in range(3):
        before = value
        value = _FILLER_HEAD.sub("", value).strip()
        value = _FILLER_TAIL.sub("", value).strip()
        value = value.strip(_EDGE).strip("《》 \u3000")
        if value == before:
            break
    value = value.strip()

    # 量词开头：「唱个 晴天」「唱首晴天」「唱一首 晴天」。
    # 削完要还能当歌名才用，否则退回原样——《一个人》不能被削成《人》。
    for quantifier in ("一首", "一个", "首", "个"):
        if value.startswith(quantifier):
            stripped = value[len(quantifier):].strip(_EDGE).strip("《》 \u3000").strip()
            if len(stripped) >= 2 and looks_like_song(stripped):
                return stripped
    return value



def _has_command(value: str) -> bool:
    return any(word in value for word in COMMANDS)


def clean_text(text: str) -> str:
    """洗掉平台装饰：房名前缀、昵称前缀、[捂脸] 之类表情标签、首尾标点。"""
    value = str(text or "").strip()
    value = _ROOM_TAG.sub("", value)
    match = _NAME_PREFIX.match(value)
    # 「点歌：晴天」的前缀本身就是点歌词，别当昵称洗掉
    if match and not _has_command(match.group(0)):
        value = value[match.end():]
    value = _EMOJI_TAG.sub("", value)
    return value.strip(_EDGE)


def _locate(text: str):
    """找到最早出现的点歌词；同一位置取更长的那个（COMMANDS 已按长度排好）。"""
    best = None
    for word in COMMANDS:
        index = text.find(word)
        if index < 0:
            continue
        if best is None or index < best[0]:
            best = (index, word)
    return best


def _clean_name(name: str) -> str:
    return clean_song_name(name)


def looks_like_song(name: str) -> bool:
    """歌名该长什么样：2~30 字、不带句末标点、不以语气词开头、不是一句聊天。"""
    value = str(name or "").strip()
    if len(value) < 2 or len(value) > 30:
        return False
    if value[0] in _BAD_START:
        return False
    if _SENTENCE_MARK.search(value):
        return False
    lowered = value.lower()
    return not any(word in lowered for word in _NOISE)


def decide(text: str, source: str = "", song: str = "") -> dict:
    """返回 {action: original/cover/query/ask/ignore, song, mode, keyword, reason}。"""
    source = str(source or "").strip().lower()
    song = str(song or "").strip()
    if source in TRUSTED:
        return {"action": "original", "song": song, "mode": "", "keyword": "",
                "reason": "trusted-source"}
    body = clean_text(text)
    if not body:
        return {"action": "ignore", "song": "", "mode": "", "keyword": "",
                "reason": "missing-text"}
    if body in QUERY_COMMANDS:
        return {"action": "query", "song": "", "mode": "", "keyword": "",
                "reason": "balance-query"}
    if body.startswith(("会不会", "唱得", "唱歌需要", "唱歌是什么")):
        return {"action": "ignore", "song": "", "mode": "", "keyword": "",
                "reason": "not-song-name"}
    hit = _locate(body)
    if hit is None:
        return {"action": "ignore", "song": "", "mode": "", "keyword": "",
                "reason": "no-command-word"}
    index, keyword = hit
    derived = _clean_name(body[index + len(keyword):])
    name = song or derived
    if not name or name in GENERIC:
        return {"action": "ask", "song": "", "mode": "", "keyword": keyword,
                "reason": "no-song-name"}
    if len(name) > 30:
        return {"action": "ignore", "song": "", "mode": "", "keyword": keyword,
                "reason": "song-too-long"}
    if not song and not looks_like_song(name):
        return {"action": "ignore", "song": "", "mode": "", "keyword": keyword,
                "reason": "not-song-name"}
    mode = "cover" if keyword in COVER_COMMANDS else "original"
    return {"action": mode, "song": name, "mode": mode,
            "keyword": keyword, "reason": "ok"}
