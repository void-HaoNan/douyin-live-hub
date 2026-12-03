"""游戏模式下的主动互动：挑一个最近说过话的观众，结合他说的内容和游戏状态，主动搭一句。

和「空闲气泡」的区别：
- 空闲气泡是没人说话时自言自语，只出字；
- 这里是**点名对话**：必须真的有个观众说过话，说出来的话要带上他的名字和他的内容，
  而且要走语音；但它仍算主动发言，主播/观众回复可以抢占。

设计约束（一条一条加出来的）：
1. 只在游戏模式（`lib.game_mode.active()`）才主动找观众，平时不打扰；
2. 只挑真人观众：跳过主播自己、跳过带脏字的昵称（复用 stardew/弹幕那套屏蔽词思路）；
3. 两分钟内说过话才算「在场」，同一个人 10 分钟内只主动搭一次，避免盯着一个人薅；
4. 说话冷却：默认 45 秒一条，且要等语音仲裁空闲（有人正在说就不抢）；
5. 模型不给内容就退回一句模板，别冷场（模板只用来兜底，正常都走模型）。

输出走 `commentary_voice.speak_async(..., kind="proactive")`：主动互动也是主动发言，
让主播/观众回复优先，不能占用观众回复的最高档。只有播放 completed 才计入次数。
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.request

from lib import game_mode, llm_pick, reply_performance, settings, stardew_bridge

HERE = os.path.dirname(os.path.abspath(__file__))
EVENTS = os.path.join(HERE, "data", "events.jsonl")
CHAT = os.path.join(HERE, "data", "chat_log.jsonl")

#: 两分钟内说过话才算「在场」
PRESENT_SECONDS = 120.0
#: 同一个人多久内不重复主动搭话
SAME_VIEWER_GAP = 600.0
#: 两条主动互动之间至少隔多久
SPEAK_GAP = 45.0
#: 名字里带这些就不点名（和弹幕屏蔽词一个思路，别把逆天名字念出来）
BLOCKED_NAME_WORDS = ("傻逼", "煞笔", "sb", "爹", "妈", "老婆", "老公", "爸爸")

_TEMPLATES = [
    "{name}，你这句「{snippet}」我记着了，等下就试试。",
    "{name} 说得对，{snippet}。",
    "刚 {name} 说「{snippet}」，我这边{state}，正好赶上。",
]

_STATE = {"last_at": 0.0, "last_name": "", "count": 0, "last_text": "", "last_error": ""}


def clean_line(text: str) -> str:
    """清掉表情符号和多余空白：语音念到 emoji 会读出奇怪的东西。"""
    import re

    value = str(text or "")
    value = re.sub(r"[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F]", "", value)
    value = re.sub(r"\s+", "", value)
    return value.strip("，。、 ")


def _tail(path: str, limit: int = 200) -> list:
    """读文件末尾若干行（events/chat_log 都是追加写，不整读）。"""
    from lib import textutil

    return textutil.tail_json(path, limit)


def _blocked(name: str) -> bool:
    text = str(name or "").lower().replace(" ", "")
    return any(word in text for word in BLOCKED_NAME_WORDS)


def _proactive_enabled() -> bool:
    """主动发言的唯一开关：chat.recall 打开且 reply_performance 的有效间隔 > 0。"""
    try:
        if not bool(settings.get("chat.recall", True)):
            return False
        check = getattr(reply_performance, "enabled", None)
        if callable(check):
            return bool(check())
        gap = reply_performance.effective().get("active_gap")
        if gap is None:
            gap = settings.get("chat.min_gap", 45)
        return float(gap or 0) > 0
    except Exception:  # noqa: BLE001 - 设置读不到按旧行为开着
        return True


def recent_viewers(now: float | None = None) -> list:
    """最近两分钟内说过话的观众：[{name, text, ts}]，主播自己和机器人的话都不算。"""
    now = time.time() if now is None else now
    rows = _tail(EVENTS)
    out = []
    for item in rows:
        kind = str(item.get("type") or "")
        if kind != "chat":
            continue
        name = str(item.get("nickname") or "").strip()
        text = str(item.get("text") or "").strip()
        try:
            ts = float(item.get("ts") or 0)
        except (TypeError, ValueError):
            continue
        if not name or not text or name in ("主播", "大肥鱼"):
            continue
        if _blocked(name):
            continue
        if now - ts > PRESENT_SECONDS:
            continue
        out.append({"name": name, "text": text, "ts": ts})
    return out


def pick_viewer(candidates: list, now: float | None = None) -> dict | None:
    """挑一个观众：优先最近说话、且最近没被主动搭过的。"""
    now = time.time() if now is None else now
    if _STATE["last_name"] and now - float(_STATE["last_at"] or 0) < SAME_VIEWER_GAP:
        recent_name = _STATE["last_name"]
        candidates = [c for c in candidates if c["name"] != recent_name]
    if not candidates:
        return None
    return max(candidates, key=lambda c: c["ts"])


def should_engage(now: float | None = None, speaking: bool = False) -> tuple[bool, str]:
    """现在要不要主动搭话。返回 (要不要, 理由)。"""
    now = time.time() if now is None else now
    if not _proactive_enabled():
        return False, "主动发言已关闭"
    if not game_mode.active():
        return False, game_mode.reason()
    if speaking:
        return False, "有人正在说话"
    gap = now - float(_STATE["last_at"] or 0)
    if _STATE["last_at"] and gap < SPEAK_GAP:
        return False, f"刚搭过话（{gap:.0f} 秒前）"
    if not recent_viewers(now):
        return False, "最近没观众说话"
    return True, "可以搭话"


def build_prompt(viewer: dict, state: dict | None, recent: list) -> str:
    """给模型的要求：点名 + 引用他的内容 + 结合游戏状态，一句话。"""
    name = viewer.get("name") or "观众"
    said = viewer.get("text") or ""
    facts = stardew_bridge.summary(state) if state else ""
    context = "；".join(f"{r['name']}：{r['text'][:20]}" for r in recent[-3:])
    return (
        "你在直播间里主动搭话，只输出一句话，二十到四十个字，口语，别用表情和列表。\n"
        f"要点名跟「{name}」说，并且回应他刚说的「{said}」。\n"
        f"当前游戏状态：{facts or '（读不到，别编具体数字）'}\n"
        f"刚才的对话：{context or '（没有）'}\n"
        "不要用「大家好」开场，不要问两个问题，不要说教。"
    )


def _chat_conn() -> dict:
    """当前选中的文字聊天连接：base/key/model 全部由它决定，不写死厂商。"""
    return llm_pick.chat_conn(settings.get("llm.chat_provider"))


def _ask(prompt: str, timeout: float = 20.0) -> str:
    try:
        conn = _chat_conn() or {}
    except Exception as error:  # noqa: BLE001 - 读不到连接就返回空，不假装成功
        _STATE["last_error"] = str(error)[:120]
        return ""
    base = str(conn.get("base") or "").strip().rstrip("/")
    key = str(conn.get("key") or "").strip()
    model = str(conn.get("model") or "").strip()
    if not (base and key and model):
        _STATE["last_error"] = "聊天模型连接不完整"
        return ""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 120, "temperature": 0.8,
    }, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        base + "/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + key}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", "ignore"))
        text = str((data.get("choices") or [{}])[0].get("message", {}).get("content") or "")
        return text.strip()
    except Exception as error:  # noqa: BLE001 - 失败退回模板，不记成功
        _STATE["last_error"] = str(error)[:120]
        return ""


def compose(viewer: dict, state: dict | None = None, recent: list | None = None) -> str:
    """生成一句主动互动：优先模型，失败用模板兜底。"""
    recent = recent or []
    text = _ask(build_prompt(viewer, state, recent))
    if text:
        return clean_line(text)[:80]
    template = random.choice(_TEMPLATES)
    snippet = (viewer.get("text") or "").strip()[:12]
    facts = stardew_bridge.summary(state) if state else "在打游戏"
    short_state = facts.split("，")[0] if facts else "在打游戏"
    return template.format(name=viewer.get("name") or "观众", snippet=snippet,
                           state=short_state)[:80]


def tick(printer=print, speaking: bool = False) -> str:
    """主循环调这个：够条件就挑人、生成并说出来。返回说出口的文字（没说返回空）。"""
    ok, _why = should_engage(speaking=speaking)
    if not ok:
        return ""
    viewer = pick_viewer(recent_viewers())
    if not viewer:
        return ""
    state = stardew_bridge.read()
    text = compose(viewer, state, recent_viewers())
    if not text:
        return ""

    def on_result(result: str) -> None:
        if result == "completed":
            _STATE["count"] = int(_STATE.get("count") or 0) + 1
            _STATE["last_result"] = result
        else:
            _STATE["last_error"] = result

    try:
        import commentary_voice
        commentary_voice.speak_async(text, printer, kind="proactive",
                                     on_result=on_result)
    except Exception as error:  # noqa: BLE001 - 播不出来不影响下一轮
        _STATE["last_error"] = str(error)[:120]
        return ""
    _STATE.update({"last_at": time.time(), "last_name": viewer["name"],
                   "last_text": text})
    printer(f"[主动互动] {text}")
    return text


def state() -> dict:
    """给 /health 或调试看的账。"""
    return {"count": int(_STATE.get("count") or 0),
            "last_at": float(_STATE.get("last_at") or 0.0),
            "last_name": _STATE.get("last_name") or "",
            "last_text": _STATE.get("last_text") or "",
            "last_error": _STATE.get("last_error") or ""}


def start(printer=print, interval: float = 20.0) -> threading.Thread:
    """后台循环：每 interval 秒看一眼要不要主动互动。"""
    stop = threading.Event()

    def loop():
        while not stop.is_set():
            try:
                import speech_arbiter
                busy = bool(speech_arbiter.state().get("speaking"))
                tick(printer, speaking=busy)
            except Exception as error:  # noqa: BLE001 - 轮询不能挂
                _STATE["last_error"] = str(error)[:120]
            stop.wait(interval)

    thread = threading.Thread(target=loop, daemon=True, name="viewer-engage")
    thread.start()
    return thread
