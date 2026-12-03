"""没人互动时按当前游戏状态冒一句话。

按 barks 的常见做法：先根据状态挑话题（收成、钓鱼、下矿、体力、天气、村民、睡觉），
再让当前聊天模型用不确定的语气猜一句（大概/估计/说不定）。模型失败就返回空、
按 20→40→80→120 秒退避，不拿模板句冒充模型输出。

触发：看 data/chat_log.jsonl 里最后一条用户消息的时间，静默超过 idle_gap 秒后
每隔 idle_interval 秒一条。AI 回复和系统通知不重置静默，文件写入时间也不当成用户活动。
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
import urllib.request

from lib import chat_activity, game_profile, policy

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHAT_LOG = os.path.join(ROOT, "data", "chat_log.jsonl")
BUBBLE = os.path.join(os.environ.get("APPDATA", ""), "dsh-pet-bubble", "say.txt")
MODEL_TIMEOUT = 12
MODEL_BACKOFF = (20.0, 40.0, 80.0, 120.0)

_STOP = threading.Event()
_THREAD: threading.Thread | None = None
_STATE = {"started_at": 0.0, "last_post": 0.0, "last_text": "", "last_topic": "",
          "model_failures": 0, "model_next_at": 0.0}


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
    """把完整的 base/key/model 拼成请求；地址和模型都只来自当前聊天连接。"""
    base = str(conn.get("base") or "").rstrip("/")
    key = str(conn.get("key") or "")
    model = str(conn.get("model") or "")
    body = json.dumps({
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 80,
        "temperature": 0.8,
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
    return str(content).strip()


def _ask(prompt: str, now: float | None = None) -> str:
    """问当前聊天模型；失败进入退避并返回空串，不拿模板冒充。"""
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


def _state() -> dict | None:
    try:
        from lib import stardew_bridge
        return stardew_bridge.read()
    except Exception:
        return None


def _pick_topic(state: dict | None) -> str:
    """按状态挑话题；挑不到就随机一个。"""
    if not state:
        return random.choice(["weather", "harvest", "fishing"])
    player = state.get("player") or {}
    try:
        stamina = float(player.get("stamina") or 0)
        money = float(player.get("money") or 0)
        clock = int(state.get("time") or 0)
    except (TypeError, ValueError):
        stamina, money, clock = 0, 0, 0
    weather = str(state.get("weather") or "")
    npcs = state.get("npcs") or []
    if clock >= 2200:
        return "sleep"
    if stamina and stamina < 80:
        return "stamina"
    if npcs and random.random() < 0.4:
        return "villager"
    if weather in ("rain", "storm", "snow"):
        return "weather" if random.random() < 0.5 else "fishing"
    if clock < 1200:
        return random.choice(["harvest", "harvest", "villager"])
    if money >= 2000:
        return "money"
    return random.choice(["mining", "fishing", "harvest", "villager"])


TOPIC_LABEL = {
    "harvest": "今天的收成会怎么样",
    "fishing": "今天能不能钓到大鱼",
    "mining": "今天下矿能挖到什么",
    "stamina": "这点体力还够不够用",
    "weather": "这天气还要不要干活",
    "villager": "今天要不要去找村民刷刷好感",
    "money": "手头这些钱能添点什么",
    "sleep": "今天还能撑到几点",
}


def _prompt(state: dict | None, topic: str) -> str:
    if state:
        player = state.get("player") or {}
        facts = "第%s天 季节%s 天气%s 地点%s 体力%s 金币%s" % (
            state.get("day"), state.get("season"), state.get("weather"),
            state.get("location"), player.get("stamina"), player.get("money"))
        if state.get("npcs"):
            facts += " 附近的村民：" + "、".join(str((n or {}).get("name")) for n in state.get("npcs")[:3])
    else:
        facts = "当前没有游戏数据"
    label = TOPIC_LABEL.get(topic, "现在的情况")
    return ("你是主播旁边看人玩星露谷的搭子。当前情况：%s。\n"
            "围绕「%s」猜一句，二十到三十五个字，口语，像熟人随口一说；\n"
            "必须用不确定的说法（大概、估计、说不定、看运气），不要下结论；\n"
            "天气、季节、体力、金币必须和上面的数据一致，不能编；\n"
            "只输出中文，不许出现英文单词；不要教主播怎么玩，不要列表，"
            "不要感叹号堆情绪，不要重复上一句。"
            % (facts, label))


def compose(state: dict | None, topic: str, now: float | None = None) -> str:
    """用当前聊天模型生成一句；失败返回空串并进入退避，不拿模板冒充。"""
    if _STOP.is_set():
        return ""
    return _ask(_prompt(state, topic), now=now)


def _silent_for(now: float | None = None) -> float:
    """用户已经安静多少秒；没有用户记录时从本次启动算起。

    只认聊天日志里的用户行：AI 回复、系统通知、文件 mtime 都不推进这个时间。
    """
    now = time.time() if now is None else float(now)
    stamp = chat_activity.last_user_ts(path=CHAT_LOG)
    if stamp is None:
        stamp = float(_STATE["started_at"] or now)
    return max(0.0, now - stamp)


def _due(now: float | None = None) -> bool:
    """静默够 idle_gap、且离上一次气泡够 idle_interval，才轮到空闲气泡。"""
    now = time.time() if now is None else float(now)
    if _silent_for(now) < float(game_profile.idle_gap()):
        return False
    return now - float(_STATE["last_post"] or 0.0) >= float(game_profile.idle_interval())


def _post(text: str) -> bool:
    """空闲气泡也走统一调度器（只出字不出声）。"""
    try:
        from lib import speech_bus

        return speech_bus.request(text, "idle", prio=policy.BUBBLE_WELCOME, speak=False)
    except Exception:  # noqa: BLE001 - 调度器不可用就不出字
        return False


def _game_active() -> bool:
    """只有「解说开着 + 选了游戏 + 游戏真的在跑」才允许冒游戏气泡。

    坑：游戏关掉后 bridge_data.json 还留在盘上，read() 照样能读到几小时前的旧数据，
    不加这个判断就会一直拿旧状态编气泡。
    """
    try:
        from screen_vision import commentary_on
        if not commentary_on():
            return False
    except Exception:
        pass
    profile = game_profile.current()
    if not profile:
        return False
    if str(profile.get("source") or "") == "bridge":
        try:
            from lib import stardew_bridge
            return bool(stardew_bridge.alive(10.0))
        except Exception:
            return False
    return True


def _loop(printer=print) -> None:
    _STATE["started_at"] = time.time()
    while not _STOP.is_set():
        try:
            if not _game_active():
                _STOP.wait(5.0)
                continue
            now = time.time()
            if _due(now):
                state = _state()
                topic = _pick_topic(state)
                text = compose(state, topic, now=now)
                if text and text != _STATE["last_text"] and _post(text):
                    _STATE["last_text"] = text
                    _STATE["last_topic"] = topic
                    _STATE["last_post"] = time.time()
                    printer(f"[空闲气泡:{topic}] 已排队")
        except Exception:
            pass
        _STOP.wait(4.0)


def start(printer=print) -> None:
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return
    _STOP.clear()
    _THREAD = threading.Thread(target=_loop, args=(printer,), daemon=True)
    _THREAD.start()


def stop() -> None:
    _STOP.set()
