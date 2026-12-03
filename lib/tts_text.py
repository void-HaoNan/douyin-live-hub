"""把回复文本收拾成 GPT-SoVITS 念得出来的样子。

2026-11-12 实测（25 个样本，证据见 docs/语音合成哑火-文本过滤与超时-20261112.md）：
9880 的中文前端遇到它不认识的字符（假名、韩文、藏文标记、组合符）时，会在 **200 已经发出去
之后**才抛异常，uvicorn 直接把连接掐断。中台这边只看到 aiohttp 的
`ClientPayloadError: ... <TransferEncodingError: 400 ...>`——那个 400 是解析器的错误码，
不是上游状态码，日志语义完全指错方向，还会连累守护把语音合成重启。

所以入口（`handle_tts_stream`）先过一遍筛，口径按 2026-11-12 用户定的来：
- 假名：整句跳过（日文歌名只剔几个假名会剩下「秒針噛」这种更糟的东西）；
- 其它念不出的字符（韩文、符号、藏文标记、组合符、希腊/西里尔字母）：只从这句里剔掉；
- 剔完一个能念的字都不剩：整句丢；整段都丢了就返回空串，由调用方回 400。
"""
from __future__ import annotations

#: 句读：切句只按这些走
SEPARATORS = "，。！？；：、,.!?;:\n"

#: 假名：出现就整句跳过
_KANA = (
    (0x3040, 0x30FF),  # 平假名 + 片假名
    (0x31F0, 0x31FF),  # 片假名语音扩展
)

#: 汉字（含扩展 A 与兼容区）
_CJK = ((0x4E00, 0x9FFF), (0x3400, 0x4DBF), (0xF900, 0xFAFF))

#: 允许留下的标点。只放实测过的这些，别用 Unicode 的 P* 整类——下划线也在里面，
#: 送进 9880 会不会念成「下划线」没人验证过。
_PUNCT = frozenset("，。！？；：、,.!?;:…—～~·\"'“”‘’（）()《》〈〉【】「」『』-")


def _within(char: str, ranges) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in ranges)


def _readable(char: str) -> bool:
    """这个字会不会被当成一个音念出来。"""
    if _within(char, _CJK):
        return True
    # ASCII 字母数字 + 全角字母数字（中文前端认它们）
    return char.isalnum() and (char.isascii() or 0xFF10 <= ord(char) <= 0xFF5A)


def _allowed(char: str) -> bool:
    """能留在文本里的字：能念的 + 白名单标点 + 空白。"""
    return _readable(char) or char.isspace() or char in _PUNCT


def _has_kana(text: str) -> bool:
    return any(_within(char, _KANA) for char in text)


def _clauses(text: str) -> list:
    """切成 (正文, 句读)；句读跟着它前面那句走。"""
    parts, buffer = [], ""
    for char in text:
        if char in SEPARATORS:
            parts.append((buffer, char))
            buffer = ""
        else:
            buffer += char
    if buffer:
        parts.append((buffer, ""))
    return parts


def _tidy(text: str) -> str:
    """收尾：连续句读压成一个，去掉扛不住的收尾标点。"""
    result = text.strip()
    for mark in SEPARATORS:
        while mark * 2 in result:
            result = result.replace(mark * 2, mark)
    while result and result[0] in "，、；：,;:":
        result = result[1:]
    return result.strip("，、；：,;:\n ")


#: 句首叹词：单字后面跟个逗号时会被 9880 拉成很长一个音（实测 7.64s vs 3.28s）。
#: 只处理出现在**整句开头**的，句中的「唔」是正常语气，不动。
_LEADING_FILLERS = ("唔", "嗯", "哎", "诶", "哦", "啊", "欸", "唉", "呃")


def strip_leading_filler(text: str) -> str:
    """去掉句首的「唔，」「嗯，」这类叹词，最多三层。"""
    result = str(text or "").lstrip()
    for _ in range(3):
        stripped = False
        for word in _LEADING_FILLERS:
            for tail in ("，", ",", "、", " ", "　"):
                if result.startswith(word + tail):
                    result = result[len(word) + len(tail):].lstrip()
                    stripped = True
                    break
            if stripped:
                break
        if not stripped:
            break
    return result


def clean(text: str) -> tuple:
    """返回 (能念的文本, 被跳过的片段)。

    第二个值只给日志用：没跳过任何东西时是空串。
    """
    kept_parts, dropped = [], []
    for body, tail in _clauses(strip_leading_filler(text)):
        if _has_kana(body):
            dropped.append(body.strip())
            continue
        kept = "".join(char for char in body if _allowed(char)).strip()
        if not any(_readable(char) for char in kept):
            if body.strip():
                dropped.append(body.strip())
            continue
        kept_parts.append((kept, tail))
    note = "、".join(part for part in dropped if part)[:60]
    if not kept_parts:
        return "", note
    out = ""
    for kept, tail in kept_parts:
        if out:
            out += "，"
        out += kept + tail
    return _tidy(out), note


def is_stream_cut(error: BaseException) -> bool:
    """上游 200 之后把连接掐断——不是 9880 没起，也不是客户端先断。

    aiohttp 的文案固定是 `Response payload is not completed: <TransferEncodingError: 400, ...>`，
    里面那个 400 是 HTTP 解析器的错误码，**不是**上游状态码，别再拿它当「9880 返回 400」查。
    """
    if type(error).__name__ == "ClientPayloadError":
        return True
    text = str(error).lower()
    return "payload is not completed" in text or "transferencodingerror" in text
