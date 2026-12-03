"""主动聊天：只有一条主动状态机，只由用户活动推进静默。

规则（2026-11-17 M6 统一）：
- 开关只有一个：``chat.recall``；间隔只有一个：``reply_performance.effective()["active_gap"]``。
- 首次和连续发言用同一个间隔，不再有 3/90/480 秒的第二套规则和递增退避。
- 静默只看聊天日志里的用户行（lib.chat_activity）；AI 回复和系统通知不重置。
- 启动/重启只建立基线，不把启动前很久的静默补成一串主动发言。
- 没有用户记录不生成；关闭后不生成、不排队。
- 模型失败按 20→40→80→120 秒退避，不用模板句掩盖失败。
- 播放结果由 ``speech_bus.request(..., on_result=...)`` 回报；只有 completed
  才更新 last_say / last_text / 节奏，失败、被抢占、不可用都不算说过。
"""
from __future__ import annotations

import json
import os
import random
import re
import threading
import time
import urllib.request

from lib import chat_activity, policy

ROOT = os.path.dirname(os.path.abspath(__file__))
CHAT_LOG = os.path.join(ROOT, "data", "chat_log.jsonl")

CONTEXT_LINES = 8
WINDOW_SECONDS = 1800
CANDIDATE_LIMIT = 12
MODEL_TIMEOUT = 12
MODEL_BACKOFF = (20.0, 40.0, 80.0, 120.0)
COMPLETED = "completed"
OUTCOMES = ("completed", "failed", "preempted", "unavailable")

_STOP = threading.Event()
_THREAD: threading.Thread | None = None
_GEN = {"token": 0}
_STATE = {
    "last_say_at": 0.0,      # 只有 completed 才写
    "last_text": "",
    "streak": 0,
    "attempt_at": 0.0,       # 每次真正尝试（生成/排队）的时间，防每秒重复
    "model_failures": 0,
    "model_next_at": 0.0,
}

EMOJI = re.compile("[\U0001F300-\U0001FAFF\U00002600-\U000027BF\uFE0F]")
FUN_HINTS = ("哈哈", "笑死", "离谱", "逆天", "绷", "草", "绝了", "神", "？", "?",
             "！", "!", "真的假的", "牛", "服了", "啊这", "6", "v我", "救命")
BORING = ("点歌", "点一首", "切歌", "下一首", "音量", "小声", "大声", "开播", "下播",
          "测试", "123", "1", "2", "3")


def clean(text: str) -> str:
    value = EMOJI.sub("", str(text or ""))
    return re.sub(r"\s+", " ", value).strip()


def enabled() -> bool:
    try:
        from lib import reply_performance

        return bool(reply_performance.enabled())
    except Exception:  # noqa: BLE001 - 读不到统一状态按关闭
        return False


def _chat(limit: int, window: float | None = None) -> list:
    """读聊天日志：window 给定时只取这么多秒内的，否则取最后 limit 条。"""
    return chat_activity.rows(path=CHAT_LOG, limit=limit, window=window)


def _silence(now: float | None = None) -> float | None:
    """用户已经安静了多少秒；没有用户记录返回 None。"""
    return chat_activity.silent_seconds(now=now, path=CHAT_LOG)


def _speaking() -> bool:
    try:
        import speech_arbiter

        holder = speech_arbiter.state().get("holder")
        return bool(holder and holder != "idle")
    except Exception:  # noqa: BLE001 - 仲裁不可用就不判断
        return False


def model_retry_delay(failures: int) -> float:
    """第 N 次失败后等多久：20→40→80→120，封顶 120。"""
    if failures <= 0:
        return 0.0
    index = min(int(failures) - 1, len(MODEL_BACKOFF) - 1)
    return MODEL_BACKOFF[index]


def _note_model_failure(now: float) -> None:
    failures = int(_STATE["model_failures"] or 0) + 1
    _STATE["model_failures"] = failures
    _STATE["model_next_at"] = float(now) + model_retry_delay(failures)


def _chat_conn() -> dict:
    from lib import llm_pick, settings

    return llm_pick.chat_conn(str(settings.get("llm.chat_provider") or ""))


def _request_parts(conn: dict, prompt: str) -> dict:
    """把完整的 base/key/model 拼成请求：地址只来自连接，不写死任何厂商。"""
    base = str(conn.get("base") or "").rstrip("/")
    key = str(conn.get("key") or "")
    model = str(conn.get("model") or "")
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 90,
        "temperature": 0.85,
    }, ensure_ascii=False).encode("utf-8")
    return {
        "url": base + "/chat/completions",
        "headers": {"Content-Type": "application/json", "Authorization": "Bearer " + key},
        "body": body,
    }


def _request_text(conn: dict, prompt: str) -> str:
    parts = _request_parts(conn, prompt)
    request = urllib.request.Request(parts["url"], data=parts["body"],
                                     headers=parts["headers"], method="POST")
    with urllib.request.urlopen(request, timeout=MODEL_TIMEOUT) as response:
        data = json.loads(response.read().decode("utf-8", "ignore"))
    content = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    return clean(str(content).strip().strip('"“”'))


def _ask(prompt: str, now: float | None = None) -> str:
    now = time.time() if now is None else float(now)
    if now < float(_STATE["model_next_at"] or 0.0):
        return ""
    try:
        conn = _chat_conn()
    except Exception:  # noqa: BLE001 - 连接解析失败按模型失败处理
        conn = {}
    if not all(str(conn.get(key) or "").strip() for key in ("base", "key", "model")):
        _note_model_failure(now)
        return ""
    try:
        text = _request_text(conn, prompt)
    except Exception:  # noqa: BLE001 - 网络/解析失败都进退避
        _note_model_failure(now)
        return ""
    if not text:
        _note_model_failure(now)
        return ""
    _STATE["model_failures"] = 0
    _STATE["model_next_at"] = 0.0
    return text


def _game_facts() -> str:
    """游戏模式开着时，返回一句游戏现状；没开或没数据返回空串。"""
    try:
        from lib import game_mode

        if not game_mode.active():
            return ""
    except Exception:  # noqa: BLE001 - 判断不了就当没开游戏
        return ""
    try:
        from lib import stardew_bridge

        state = stardew_bridge.read() or {}
    except Exception:  # noqa: BLE001 - 没有桥接数据就别提游戏
        return ""
    if not state:
        return ""
    player = state.get("player") or {}
    parts = []
    for label, key in (("第几天", "day"), ("季节", "season"), ("天气", "weather"),
                       ("地点", "location")):
        value = state.get(key)
        if value:
            parts.append(f"{label}{value}")
    for label, key in (("体力", "stamina"), ("金币", "money")):
        value = player.get(key)
        if value not in (None, ""):
            parts.append(f"{label}{value}")
    npcs = state.get("npcs") or []
    if npcs:
        names = "、".join(str((npc or {}).get("name")) for npc in npcs[:3] if npc)
        if names:
            parts.append(f"附近有{names}")
    return "；".join(parts)


def _with_game(prompt: str, facts: str) -> str:
    """把游戏现状并进提示词；没有游戏内容就原样返回。"""
    if not facts:
        return prompt
    return (prompt.replace("刚才大家聊了这些", "游戏里现在是：" + facts + "。刚才大家聊了这些")
            .replace("下面是刚才聊天里的一些句子",
                     "游戏里现在是：" + facts + "。下面是刚才聊天里的一些句子")
            + "\n可以把游戏里正在发生的事和刚才聊的内容接起来说，别硬提游戏。")


def _persona_rules() -> str:
    try:
        from lib import persona

        return persona.rules()
    except Exception:  # noqa: BLE001 - 读不到人设也要能说话
        return ""


def _row_label(row: dict) -> str:
    activity = str(row.get("activity") or "")
    if activity == chat_activity.ASSISTANT:
        return "大肥鱼"
    if activity == chat_activity.SYSTEM:
        return "系统"
    return str(row.get("role") or "观众")


def _cold_prompt(rows: list) -> str:
    lines = [f"{_row_label(row)}：{row['text']}" for row in rows]
    return (_persona_rules() + "\n刚才大家聊了这些：\n" + "\n".join(lines) +
            "\n现在冷了，你接一句，把话题顺一下再说自己的看法，"
            "十五到三十个字，口语，别用书面语，不要说「总结一下」，不要重复原话，"
            "只输出你要说的那句。不要表情符号。")


def compose_cold(rows: list, now: float | None = None) -> str:
    """短承接：模型失败时返回空串，由调用方进入退避，不拿模板冒充。"""
    if not rows:
        return ""
    return _ask(_with_game(_cold_prompt(rows), _game_facts()), now=now)


def _fun_score(text: str) -> int:
    score = 0
    for hint in FUN_HINTS:
        if hint in text:
            score += 2
    if 8 <= len(text) <= 40:
        score += 2
    if any(word in text for word in BORING):
        score -= 5
    return score


def _candidates(rows: list) -> list:
    seen = set()
    pool = []
    for row in rows:
        text = row["text"]
        if len(text) < 6 or len(text) > 60 or text in seen:
            continue
        seen.add(text)
        score = _fun_score(text)
        if score > 0:
            pool.append((score, row))
    pool.sort(key=lambda item: -item[0])
    top = [row for _, row in pool[:CANDIDATE_LIMIT * 2]]
    random.shuffle(top)
    return top[:CANDIDATE_LIMIT]


def _recall_prompt(candidates: list) -> str:
    lines = [f"{index}. {_row_label(row)}：{row['text']}"
             for index, row in enumerate(candidates, 1)]
    return (_persona_rules() + "\n下面是刚才聊天里的一些句子：\n"
            + "\n".join(lines) +
            "\n挑其中最好笑或者最有意思的一句，接着它说一句话（二十到三十五个字），"
            "像熟人随口调侃，可以自嘲或者拆台，但不要人身攻击、不要下流、不要提政治。"
            "只输出你要说的那句话，不要说你在挑哪一句，不要引号，不要列表。")


def compose_recall(rows: list, now: float | None = None) -> str:
    """挑梗：没有候选或模型失败都返回空串，由调用方决定是否兜底短承接。"""
    candidates = _candidates(rows)
    if not candidates:
        return ""
    return _ask(_with_game(_recall_prompt(candidates), _game_facts()), now=now)


def result_status(*args, **kwargs) -> str:
    """从播放结果里认出 completed/failed/preempted/unavailable，认不出返回空串。"""
    values = []
    for value in list(args) + list(kwargs.values()):
        if isinstance(value, (list, tuple)):
            values.extend(value)
        elif isinstance(value, dict):
            values.extend(value.values())
        else:
            values.append(value)
    for value in values:
        status = str(value or "").strip().lower()
        if status in OUTCOMES:
            return status
    return ""


def _apply_result(status, text: str, now: float | None = None,
                  token: int | None = None) -> bool:
    code = result_status(status)
    if code != COMPLETED:
        return False
    if _STOP.is_set():
        return False
    if token is not None and token != _GEN["token"]:
        return False
    stamp = float(now) if now is not None else float(_STATE["attempt_at"] or time.time())
    _STATE["last_say_at"] = stamp
    _STATE["last_text"] = str(text or "")
    _STATE["streak"] = int(_STATE["streak"] or 0) + 1
    return True


def _on_result(status, text: str, printer=print, token: int | None = None,
               attempt: float | None = None) -> None:
    if _apply_result(status, text, now=attempt, token=token):
        printer(f"[主动聊天] 说完一句（第 {_STATE['streak']} 次）")
    else:
        printer(f"[主动聊天] 未完成（{result_status(status) or '未知'}），不计成功")


def _post(text: str, printer, source: str, prio: int, on_result=None) -> bool:
    """交给统一调度器；播放结果通过 on_result 回来，接受排队不等于说过。"""
    try:
        from lib import speech_bus

        return bool(speech_bus.request(text, source, prio=prio, speak=True,
                                       on_result=on_result))
    except Exception:  # noqa: BLE001 - 调度器不可用就这一句不说
        return False


def _tick(now: float | None = None, printer=print, token: int | None = None) -> str:
    """主动状态机走一拍；返回真正排上队的文本，没生成/没排队返回空串。"""
    now = time.time() if now is None else float(now)
    if _STOP.is_set():
        return ""
    if token is not None and token != _GEN["token"]:
        return ""
    try:
        from lib import reply_performance

        if not enabled():
            return ""
        gap = max(0.0, float(reply_performance.effective()["active_gap"]))
    except Exception:  # noqa: BLE001 - 读不到统一状态就不说
        return ""
    if gap <= 0:
        return ""

    last_user = chat_activity.last_user_ts(path=CHAT_LOG)
    if last_user is None:
        return ""
    if now - last_user < gap:
        return ""
    if now - max(float(_STATE["last_say_at"] or 0.0),
                 float(_STATE["attempt_at"] or 0.0)) < gap:
        return ""
    if now < float(_STATE["model_next_at"] or 0.0):
        return ""
    if _speaking():
        return ""

    rows = _chat(CONTEXT_LINES)
    if not rows:
        return ""

    text = compose_recall(rows, now=now)
    kind = "recall"
    prio = policy.BUBBLE_WELCOME
    if not text:
        text = compose_cold(rows, now=now)
        kind = "cold"
        prio = policy.BUBBLE_WELCOME + 1
    elif text == _STATE["last_text"]:
        # 挑梗挑回了上一句：换短承接再试一次，别让同一句梗永远占住主动发言。
        fallback = compose_cold(rows, now=now)
        if fallback and fallback != _STATE["last_text"]:
            text = fallback
            kind = "cold"
            prio = policy.BUBBLE_WELCOME + 1
    if not text:
        return ""

    # 生成期间可能被关掉、改了间隔，或用户/主播刚说了话：发送前再确认一次。
    try:
        from lib import reply_performance

        if not enabled():
            return ""
        fresh_gap = max(0.0, float(reply_performance.effective()["active_gap"]))
    except Exception:  # noqa: BLE001 - 读不到就放弃这一句
        return ""
    if fresh_gap <= 0:
        return ""
    fresh_user = chat_activity.last_user_ts(path=CHAT_LOG)
    if fresh_user is None or now - fresh_user < fresh_gap:
        return ""
    if token is not None and token != _GEN["token"]:
        return ""
    if text == _STATE["last_text"]:
        _STATE["attempt_at"] = now
        return ""

    _STATE["attempt_at"] = now
    accepted = _post(text, printer, kind, prio,
                     on_result=lambda status: _on_result(status, text, printer, token, now))
    if not accepted:
        printer(f"[主动聊天] 没排上（{kind}），等下一轮")
        return ""
    printer(f"[主动聊天:{'挑梗' if kind == 'recall' else '接话'}] 已排队")
    return text


def _mark_started(now: float) -> None:
    """启动基线：从这一刻起算，不把启动前的静默补成一串话。"""
    _STATE["last_say_at"] = float(now)
    _STATE["attempt_at"] = float(now)


def _loop(token: int, printer=print) -> None:
    while not _STOP.is_set() and token == _GEN["token"]:
        try:
            _tick(time.time(), printer, token)
        except Exception as error:  # noqa: BLE001 - 循环不能挂
            printer(f"[主动聊天] 异常：{str(error)[:80]}")
        _STOP.wait(1.0)


def start(printer=print) -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _GEN["token"] = int(_GEN["token"]) + 1
    token = _GEN["token"]
    _mark_started(time.time())
    _THREAD = threading.Thread(target=_loop, args=(token, printer), daemon=True)
    _THREAD.start()


def stop() -> None:
    global _THREAD
    _STOP.set()
    _GEN["token"] = int(_GEN["token"]) + 1
    thread = _THREAD
    _THREAD = None
    if thread and thread is not threading.current_thread():
        thread.join(timeout=2.0)


def once(kind: str = "cold", printer=print) -> str:
    """手动触发一次（调试用，不发送）。kind: cold / recall。"""
    if kind == "recall":
        return compose_recall(_chat(60, WINDOW_SECONDS))
    return compose_cold(_chat(CONTEXT_LINES))
