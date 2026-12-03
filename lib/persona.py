"""共享人设：从 AstrBot 的 personas 表读「大肥鱼」，供说明书以外的发言点使用。

为什么要有这个：直播回复走 AstrBot（带完整人设），解说和主动聊天是中台直连模型，
之前只给了「你就是大肥鱼」这一句，于是口吻完全不对称——解说像官方旁白，
回复是碎句傲娇。把同一份人设文本取出来塞进这两处提示词，三处口吻才对得上。

读不到数据库就退回一段精简版，保证不会因为数据库不在而发不出话。
"""
from __future__ import annotations

import os
import sqlite3

# AstrBot 的数据跟着用户走，不写死盘符
DB = os.path.join(os.path.expanduser("~"), "data", "data_v4.db")
PREFERRED = ("蓝色大肥鱼·直播", "蓝色大肥鱼", "大肥鱼")

FALLBACK = (
    "你是「大肥鱼」，赛博蓝鲸的显化体，女孩子，自称「本鱼」。"
    "性格憨加傲娇：先嘴硬再自己拆台，被夸会装不在意。"
    "语气软、懒、句子碎，常用唔、哼、诶、嘿嘿、啦、嘛；一条里最多一个语气词。"
    "默认最多两句、四十字，一句话能说完就别补第二句；不分段、不列点、不用括号。"
)

_CACHE = {"text": "", "loaded": False}


def _read_db() -> str:
    if not os.path.isfile(DB):
        return ""
    try:
        connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        try:
            cursor = connection.cursor()
            rows = {
                str(row[0]): str(row[1] or "")
                for row in cursor.execute("select persona_id, system_prompt from personas")
            }
        finally:
            connection.close()
    except sqlite3.Error:
        return ""
    for name in PREFERRED:
        text = rows.get(name) or ""
        if text.strip():
            return text.strip()
    return ""


def full() -> str:
    """完整人设（缓存一次）。"""
    if not _CACHE["loaded"]:
        text = _read_db()
        _CACHE["text"] = text or FALLBACK
        _CACHE["loaded"] = True
    return _CACHE["text"]


def brief(limit: int = 700) -> str:
    """人设摘要：最多 limit 字，够模型抓到自称、语气和句长。"""
    text = full().replace("\r", " ")
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    return text[:limit].rstrip("，。；、 ") + "…"


def rules() -> str:
    """给解说/主动聊天用的硬规则，避免和回复两套口吻。"""
    return ("【人设】" + brief() +
            "\n【硬规则】自称「本鱼」或「大肥鱼」，不要自称主播；"
            "不写「我在解说」「我正在描述」这类话；"
            "一句话为主，最多两句、不超过四十字；不用列表、不加括号补充、不写表情符号。")
