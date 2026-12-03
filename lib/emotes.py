"""表情含义解析：B站 和 抖音 共用同一张表、同一套算法。

表在 data/emotes.json（290 条，抓取脚本早就不在仓库里了，表本身已入库），每条长这样：
    {"platform": "bilibili", "code": "[笑哭]", "alias": [], "slug": "xk", "meaning": "笑到流泪"}

平台发来的弹幕里，表情会以文字代号出现（例如 "[doge_金箍]"、"【狗头】"、全角 "［看］"）。
模型只看代号并不知道那是情绪，所以这里把代号替换成 "[代号→含义]"，
让它读成「[狗头→坏笑、调侃]」。认不出来的代号原样保留，不瞎猜。
"""
import io
import json
import os
import re
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
TABLE = os.path.join(os.path.dirname(HERE), "data", "emotes.json")

_LOCK = threading.Lock()
_CACHE = {"mtime": 0.0, "map": {}}

TOKEN = re.compile(r"([\[【［])([^\[\]【】［］\s]{1,24})([\]】］])")


def _load() -> dict:
    """读表并按 mtime 缓存；文件更新了自动重载。"""
    try:
        mtime = os.path.getmtime(TABLE)
    except OSError:
        return {}
    with _LOCK:
        if _CACHE["mtime"] == mtime and _CACHE["map"]:
            return _CACHE["map"]
        mapping = {}
        try:
            with io.open(TABLE, encoding="utf-8-sig") as handle:
                data = json.load(handle) or {}
            for row in data.get("emotes") or []:
                meaning = str(row.get("meaning") or "").strip()
                names = [str(row.get("code") or "")] + list(row.get("alias") or [])
                for name in names:
                    key = _key(name)
                    if key and meaning:
                        mapping.setdefault(key, meaning)
        except Exception:
            mapping = {}
        _CACHE["mtime"] = mtime
        _CACHE["map"] = mapping
        return mapping


def _key(token: str) -> str:
    """"[doge]" / "【狗头】" / "/doge" 统一成 "doge"。"""
    text = str(token or "").strip()
    text = text.strip("[]【】［］")
    return text.lstrip("/").lower()


def resolve(token: str) -> str:
    """一个表情代号 → 含义；查不到返回空串。"""
    return _load().get(_key(token), "")


def annotate(text: str) -> str:
    """把文本里的表情代号换成「[代号→含义]」，认不出的原样保留。"""
    raw = str(text or "")
    if not raw or ("[" not in raw and "【" not in raw and "［" not in raw):
        return raw

    def _replace(match: re.Match) -> str:
        opening, inner, closing = match.group(1), match.group(2), match.group(3)
        meaning = resolve(inner)
        # 括号保持原样（全角就还是全角），只在里面追加含义
        return "%s%s→%s%s" % (opening, inner, meaning, closing) if meaning else match.group(0)

    return TOKEN.sub(_replace, raw)


def summary(limit: int = 8) -> str:
    """给日志/自检用：表里现在有多少条、前几个长什么样。"""
    mapping = _load()
    sample = list(mapping.items())[:limit]
    return "表情表 %d 条：%s" % (len(mapping), "、".join("%s=%s" % kv for kv in sample))
