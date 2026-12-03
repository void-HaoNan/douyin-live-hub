"""现场汇总：把四条输入合成一份「现在直播间是什么样」。

输入都只读，不改任何既有链路：
- 弹幕 / 主播语音：hub 的 tail_events 每读一行就 feed() 一次。**不另起读 events.jsonl 的线程**——
  同一个文件两份读法迟早打架（见 AGENTS 第 19 条）。
- 屏幕：screen_vision.snapshot()，受「屏幕识别」开关控制。
- 电脑声音：desktop_listen.STATE。

输出（GET /context/live）：结构化条目 + 一段中文摘要 + 每条背景的判定来源。

为什么「过模型」却又不「等模型」：这个接口在回复链路上，每等一次模型就是几百毫秒延迟
（用户 2026-11-10 明确要模型判断，不是关键词）。所以构建时先给规则结论（sources 标 rule），
同时把这一组（屏幕 / 电脑声音 / 最新一句话）丢给后台线程问模型；模型回来后同一组换成
model 结论，下一次构建直接用。模型不可用（没 key、超时）就一直是 rule：
既不卡住回复，也不会没有答案。

契约（GET /context/live）：
    {"ok": true, "at": 12.3, "mic_active": false,
     "items": [{"id": "chat:观众甲:5f3a", "kind": "danmaku", "who": "观众甲",
                "text": "这个怎么打", "at": ..., "age": 3.2, "fresh": true,
                "priority": "normal"}],
     "summary": "弹幕：观众甲：这个怎么打；屏幕上：…",
     "budget": {"chars": 32, "limit": 320},
     "sources": {"screen": "model", "desktop": "rule-no"},
     "dropped": ["screen:模型判不相关"]}
"""
from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.request
from collections import deque

from logger import get_logger

log = get_logger("context")

# ---- 窗口与预算（改这里就够，别散到调用方去） ----
DANMAKU_WINDOW = 180.0   # 弹幕看最近多久的
DANMAKU_MAX = 8          # 最多带几条
DANMAKU_CHARS = 60       # 单条截断
MIC_FRESH = 15.0         # 主播最后一句在这么多秒内算「正在说话」
# 屏幕描述的新鲜度。同一画面最快 60 秒才问一次视觉模型，30 秒窗口等于「不动就过期」，
# 所以以前绝大多数时间给出的都是「（最近没有新画面）」，模型自然从不提屏幕（2026-11-12 反馈）。
SCREEN_FRESH = 180.0
# 电脑声音的新鲜度：视频里常有几十秒没人说话的段落，25 秒会让上下文在"正要问"时刚好过期；
# 放宽到 90 秒，并继续由相关性门控决定要不要用（2026-11-13 实测浏览器放视频）。
DESKTOP_FRESH = 90.0
TOTAL_CHARS = 480        # 全部块加起来的上限（分块后单块不再互相挤占）
#: 每个块的独立预算（字）。改这里就够，调用方不需要知道。
BLOCK_LIMITS = {"screen": 120, "desktop": 120, "mic": 80, "danmaku": 160}
# 上下文里的屏幕只放一句话（够模型判断“在干什么”），细节留给按需 look_screen
SCREEN_SUMMARY_CHARS = 40
DESKTOP_SUMMARY_CHARS = 80


def _desktop_summary(text: str) -> str:
    """把一串 ASR 原文压成一句：取开头与结尾的关键分句，中间省略。

    直接用原文拼接时，一段科普视频只留得下最后半句；压成「开头…结尾」后，
    既知道在讲什么主题，又知道讲到哪了（2026-11-13 浏览器视频实测）。
    """
    raw = str(text or "").strip()
    if len(raw) <= DESKTOP_SUMMARY_CHARS:
        return raw
    parts = [one for one in raw.replace("。", "，").split("，") if one.strip()]
    if len(parts) < 3:
        return raw[:DESKTOP_SUMMARY_CHARS]
    head = "，".join(parts[:2])
    tail = "，".join(parts[-2:])
    return (head + "……" + tail)[:DESKTOP_SUMMARY_CHARS]



#: 四块的固定顺序：主播先说，再看观众，再看画面，最后是电脑里在放什么
#: 没数据时的固定占位（用户要求「没开也要带上」）
def _int_setting(key: str, default: int) -> int:
    """读设置为整数；读不到/不合法就用默认值（这些是热生效的展示参数）。"""
    try:
        from lib import reply_performance, settings

        values = reply_performance.effective()["context"]
        value = values.get(key, settings.get(key, default))
        number = int(value)
        return number if number >= 0 else default
    except Exception:  # noqa: BLE001 - 读不到就按默认
        return default


PLACEHOLDERS = {
    "danmaku": "（没有新弹幕）",
    "screen": "（最近没有新画面）",
    "desktop": "（最近没在放东西）",
}


def _screen_placeholder() -> str:
    """屏幕块没数据时写什么：区分「没开」和「开了但没新画面」。"""
    try:
        import screen_vision

        state = getattr(screen_vision, "STATE_DATA", {}) or {}
        if not state.get("enabled"):
            return "（屏幕识别没开）"
    except Exception as error:  # noqa: BLE001 - 读不到状态就按「没新画面」
        log.debug("读屏幕开关失败：%s", str(error)[:60])
    return PLACEHOLDERS["screen"]


def _desktop_placeholder() -> str:
    """电脑声音块没数据时写什么：区分「没开」和「开了但没在放」。"""
    try:
        from lib import settings

        if not settings.get("desktop.enabled"):
            return "（电脑声音没开）"
    except Exception as error:  # noqa: BLE001 - 读不到就按「没在放」
        log.debug("读电脑声音开关失败：%s", str(error)[:60])
    return PLACEHOLDERS["desktop"]


DEDUPE_WINDOW = 120.0    # 同一条消息在这段时间内只算一次（重连补播不会重复）
VERDICT_TTL = 120.0      # 模型判定结果的有效期
JUDGE_MIN_GAP = 1.5      # 两次模型判断之间至少隔这么久，别把接口打爆
JUDGE_TIMEOUT = 6.0

# 规则兜底用的词表：模型还没回来（或不可用）时先按这些字判断
SCREEN_WORDS = ("这个", "这关", "这块", "这里", "刚才", "看上", "屏幕", "画面",
                "游戏", "boss", "怪", "血", "掉", "卡住", "怎么过", "打到")
DESKTOP_WORDS = ("歌", "音乐", "声音", "听", "放", "bgm", "唱", "耳机", "好听", "吵")

_EVENTS: deque = deque(maxlen=40)
_SEEN: dict[str, float] = {}
_LOCK = threading.Lock()

# 模型判定：key = (屏幕文本, 电脑声音文本, 最新一句话) 的指纹 → {screen, desktop, at}
_JUDGE: dict[str, dict] = {}
_QUEUE: dict | None = None
_WAKE = threading.Event()
_THREAD: threading.Thread | None = None
_LAST_CALL = {"at": 0.0}
_CONN = {"conn": None, "at": 0.0}


def _event_id(kind: str, who: str, text: str) -> str:
    """同一条消息的稳定 id：不含时间戳，重连补播（ts 可能被重写）也能认出来是同一条。"""
    digest = hashlib.md5(f"{kind}|{who}|{text}".encode()).hexdigest()[:6]
    return f"{kind}:{who or '-'}:{digest}"


def feed(line: str) -> None:
    """收一条 events.jsonl 的原始行；只认 chat（弹幕）和 mic（主播），其它类型直接忽略。

    进人、关注、抢话不是「现场说了什么」，不带进上下文；忽略也不报错。
    """
    try:
        record = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return
    if not isinstance(record, dict):
        return
    kind = {"chat": "danmaku", "mic": "mic"}.get(str(record.get("type") or ""))
    if not kind:
        return
    text = str(record.get("text") or "").strip()
    if not text:
        return
    who = str(record.get("nickname") or "").strip() or ("主播" if kind == "mic" else "观众")
    now = time.time()
    try:
        at = float(record.get("ts") or now)
    except (TypeError, ValueError):
        at = now
    event_id = _event_id(kind, who, text)
    with _LOCK:
        for old, seen_at in list(_SEEN.items()):
            if now - seen_at > DEDUPE_WINDOW:
                del _SEEN[old]
        if event_id in _SEEN:
            return
        _SEEN[event_id] = now
        _EVENTS.append({"id": event_id, "kind": kind, "who": who, "text": text, "at": at})


def _context_minutes() -> float:
    """多久把总线压成一句小结（分钟）；0 表示不压。"""
    try:
        from lib import reply_performance

        value = float(reply_performance.effective()["context"].get("live.context_minutes", 5))
    except Exception:  # noqa: BLE001 - 设置读不到就按默认 5 分钟
        value = 5.0
    return max(0.0, min(30.0, value))


_SUMMARY = {"text": "", "at": 0.0}


def dialog_summary() -> str:
    """最近一句「刚才在聊什么」的小结；没压过就是空。"""
    with _LOCK:
        return str(_SUMMARY.get("text") or "")


def _compress_once() -> str:
    """把最近 40 条压成一句；用中台直连那个聊天模型，便宜且不占 AstrBot。"""
    with _LOCK:
        items = [f"{_label(str(i.get('kind') or ''), str(i.get('who') or ''))}：{i.get('text')}"
                 for i in _EVENTS][-40:]
    if not items:
        return ""
    conn = _chat_conn()
    if not conn.get("api_key"):
        return ""
    prompt = ("把下面这段直播间的对话压成一句中文小结，不超过四十字，"
              "说清谁在聊什么、主播最后在做什么，不要加任何客套：\n" + "\n".join(items))
    payload = json.dumps({
        "model": conn.get("model"),
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 80, "temperature": 0.3,
    }).encode()
    request = urllib.request.Request(
        str(conn.get("base_url") or "").rstrip("/") + "/chat/completions", data=payload,
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + str(conn.get("api_key") or "")})
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            data = json.loads(response.read().decode("utf-8", "ignore"))
        text = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    except Exception as error:  # noqa: BLE001 - 压不出来就继续用上一条
        log.warning("[现场] 小结失败：%s", str(error)[:80])
        return ""
    return text.strip()[:120]


def _summary_loop() -> None:
    """后台线程：每 60 秒看一眼，到点了就把总线压成一句小结。"""
    while True:
        try:
            minutes = _context_minutes()
            if minutes > 0 and time.time() - float(_SUMMARY.get("at") or 0) >= minutes * 60:
                text = _compress_once()
                with _LOCK:
                    _SUMMARY["at"] = time.time()
                    if text:
                        _SUMMARY["text"] = text
        except Exception as error:  # noqa: BLE001 - 小结线程不能挂
            log.warning("[现场] 小结线程：%s", str(error)[:80])
        time.sleep(60)


def start_summary(printer=print) -> None:
    """由 hub 启动：起一个小结线程（只起一次）。"""
    if getattr(start_summary, "_started", False):
        return
    start_summary._started = True
    threading.Thread(target=_summary_loop, daemon=True).start()
    printer(f"[现场] 上下文小结线程已启动（{_context_minutes():.0f} 分钟）")


def recent(n: int = 8) -> list[dict]:
    """最近 n 条（测试和排查用）。"""
    with _LOCK:
        return list(_EVENTS)[-n:]


def _context_limit() -> int:
    """总线给模型带多少条：设置页「对话上下文条数」（默认 20）。"""
    try:
        value = _int_setting("voice.direct_context", 20)
    except Exception:  # noqa: BLE001 - 设置读不到就用默认
        value = 20
    return max(1, min(80, value))


def _label(kind: str, who: str) -> str:
    """固定短标签：谁、走哪个通道。模型靠它区分人和渠道，几乎不占 token。"""
    if kind == "mic":
        # 麦克风里说话的就是主播本人；不带具体姓名，换人/发布都不需要改代码
        return "麦克风·主播"
    if kind == "reply":
        return f"回复·{who or '主播'}"
    if kind == "system":
        return "系统"
    return f"弹幕·{who or '观众'}"


def lines(limit: int | None = None) -> list[str]:
    """最近 N 条对话，带身份标签：弹幕·昵称 / 麦克风·主播 / 回复·谁。

    直连和 AstrBot 都读这一份，谁说了什么、谁回了谁，两边看到的一样。
    """
    total = _context_limit() if limit is None else max(1, int(limit))
    with _LOCK:
        items = list(_EVENTS)[-total:]
    out = []
    for item in items:
        text = _clip(str(item.get("text") or ""), 80)
        if not text:
            continue
        out.append(f"{_label(str(item.get('kind') or 'danmaku'), str(item.get('who') or ''))}：{text}")
    return out


def note(kind: str, who: str, text: str, reply_to: str = "") -> None:
    """写一条对话进总线：kind=mic/reply/system，供另一条链路读取。

    直连回完一句、AstrBot 回完一句都往这里写，两边的上下文才能对上。
    """
    text = str(text or "").strip()
    if not text:
        return
    now = time.time()
    with _LOCK:
        _EVENTS.append({"id": _event_id(kind, who, text), "kind": kind,
                        "who": str(who or ""), "text": text[:200], "at": now,
                        "reply_to": str(reply_to or "")})


def reset() -> None:
    """清空内存状态（测试用；中台进程里永远不该有人调它）。"""
    with _LOCK:
        _EVENTS.clear()
        _SEEN.clear()
        _JUDGE.clear()


def _clip(text: str, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _screen_now() -> tuple[str, float]:
    """屏幕最新描述；开关关着或没数据返回空串。"""
    try:
        import screen_vision

        data = screen_vision.snapshot() or {}
        text = str(data.get("text") or "").strip()
        # 时间戳取「最近一次模型描述」与「最近一次哈希校验」的较大者：
        # 画面没变时每 2.5 秒都在校验，描述一直有效，不该因为没重新问模型就算过期。
        stamp = max(float(data.get("at") or 0.0), float(data.get("checked_at") or 0.0))
        app = str(data.get("app") or "").strip()
        if text and app:
            text = f"（当前窗口：{_clip(app, 24)}）{text}"
        return text, stamp
    except Exception as error:  # noqa: BLE001 - 屏幕模块坏了不能拖垮现场汇总
        log.warning("读屏幕描述失败：%s", str(error)[:60])
        return "", 0.0


def _app_label() -> str:
    """电脑声音正在放哪个应用（Edge / 网易云…），取不到返回空串。

    只做展示用：块标签写成「电脑在放·Edge」，模型才知道这段是「谁在放什么」，
    不会把视频内容当成主播说的话。
    """
    try:
        import desktop_listen

        name = str((getattr(desktop_listen, "STATE", {}) or {}).get("app") or "").strip()
        if name:
            return name
    except Exception as error:  # noqa: BLE001 - 读不到就看设置
        log.debug("读电脑声音应用名失败：%s", str(error)[:60])
    try:
        from lib import settings

        raw = str(settings.get("desktop.app") or "").strip()
        return os.path.splitext(raw)[0] if raw else ""
    except Exception:  # noqa: BLE001 - 都没有就不带应用名
        return ""


def _desktop_now() -> tuple[str, float]:
    """电脑声音最新一句；没开或没数据返回空串。"""
    try:
        import desktop_listen

        state = getattr(desktop_listen, "STATE", {}) or {}
        return str(state.get("text") or "").strip(), float(state.get("at") or 0.0)
    except Exception as error:  # noqa: BLE001 - 电脑声音模块坏了不能拖垮现场汇总
        log.warning("读电脑声音失败：%s", str(error)[:60])
        return "", 0.0


def _rule_relevant(kind: str, latest: str) -> bool:
    """规则兜底：看最新一句话里有没有指向那路背景的字。"""
    text = str(latest or "").lower()
    words = SCREEN_WORDS if kind == "screen" else DESKTOP_WORDS
    return any(word in text for word in words)


def _combo_key(screen_text: str, desktop_text: str, latest: str) -> str:
    raw = f"{screen_text}|{desktop_text}|{latest}"
    return hashlib.md5(raw.encode()).hexdigest()[:12]


def _chat_conn() -> dict:
    """判断用的模型：跟 AstrBot 里选的那个文字聊天模型，60 秒缓存（换模型不用重启）。"""
    now = time.time()
    cached = _CONN.get("conn")
    if cached and now - float(_CONN.get("at") or 0) < 60.0:
        return cached
    conn: dict = {}
    try:
        from lib import llm_pick, settings

        chosen = ""
        try:
            chosen = str(settings.get("llm.chat_provider") or "")
        except Exception:  # noqa: BLE001 - 读不到设置就用第一个可用提供商
            chosen = ""
        conn = llm_pick.chat_conn(chosen)
    except Exception as error:  # noqa: BLE001 - AstrBot 配置读不到就退回规则
        log.debug("读聊天提供商失败：%s", str(error)[:60])
        conn = {}
    ok = bool(conn.get("base") and conn.get("key") and conn.get("model"))
    conn = conn if ok else {}
    _CONN["conn"] = conn
    _CONN["at"] = now
    return conn


def _judge_once(screen_text: str, desktop_text: str, latest: str) -> dict | None:
    """问一次模型：这两条背景跟这句话有没有关系。失败返回 None（调用方继续用规则）。"""
    conn = _chat_conn()
    if not conn:
        return None
    body = json.dumps({
        "model": conn["model"],
        "temperature": 0,
        "max_tokens": 40,
        "messages": [
            {"role": "system",
             "content": "你只做相关性判断，不聊天。输出一行 JSON，不要解释、不要代码块。"},
            {"role": "user",
             "content": "\n".join([
                 "直播间里刚有人说了这句话：「" + _clip(latest, 60) + "」",
                 "当前屏幕描述：「" + _clip(screen_text, 80) + "」",
                 "当前电脑声音描述：「" + _clip(desktop_text, 60) + "」",
                 "判断这条背景对「接这句话」有没有用（需要用才一起看就算 1）。",
                 '只输出：{"screen":1或0,"desktop":1或0}',
             ])},
        ],
    }).encode("utf-8")
    request = urllib.request.Request(
        conn["base"] + "/chat/completions", data=body, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + str(conn.get("key") or "")})
    with urllib.request.urlopen(request, timeout=JUDGE_TIMEOUT) as response:
        data = json.loads(response.read().decode("utf-8", "ignore"))
    content = str(((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "")
    start, end = content.find("{"), content.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        row = json.loads(content[start:end + 1])
    except json.JSONDecodeError:
        return None
    return {"screen": bool(int(row.get("screen") or 0)),
            "desktop": bool(int(row.get("desktop") or 0))}


def _request_judge(key: str, screen_text: str, desktop_text: str, latest: str) -> None:
    """把这一组丢给后台线程；只保留最新一组，旧的没判完就作废（现场一直在变）。"""
    global _QUEUE, _THREAD
    with _LOCK:
        _QUEUE = {"key": key, "screen": screen_text, "desktop": desktop_text, "latest": latest}
    _WAKE.set()
    if _THREAD is None or not _THREAD.is_alive():
        _THREAD = threading.Thread(target=_loop, name="live-context-judge", daemon=True)
        _THREAD.start()


def _loop() -> None:
    while True:
        _WAKE.wait(2.0)
        _WAKE.clear()
        with _LOCK:
            request = dict(_QUEUE) if _QUEUE else None
        if not request:
            continue
        now = time.time()
        if now - float(_LAST_CALL.get("at") or 0) < JUDGE_MIN_GAP:
            continue          # 太密了：这一组先交给规则，别把模型接口打爆
        _LAST_CALL["at"] = now
        try:
            verdict = _judge_once(request["screen"], request["desktop"], request["latest"])
        except Exception as error:  # noqa: BLE001 - 判断失败退回规则，不能把线程弄死
            log.debug("相关性判断失败：%s", str(error)[:80])
            continue
        if not verdict:
            continue
        with _LOCK:
            _JUDGE[request["key"]] = {**verdict, "at": time.time()}
            if len(_JUDGE) > 200:
                oldest = sorted(_JUDGE.items(), key=lambda item: item[1]["at"])
                for stale, _row in oldest[:100]:
                    _JUDGE.pop(stale, None)


def _verdicts(screen_text: str, desktop_text: str, latest: str) -> tuple[dict | None, str]:
    """这一组背景的模型结论：有就用（model），没有就先按规则（rule）并催一次判断。"""
    key = _combo_key(screen_text, desktop_text, latest)
    with _LOCK:
        row = _JUDGE.get(key)
    if row and time.time() - float(row.get("at") or 0) <= VERDICT_TTL:
        return {"screen": bool(row["screen"]), "desktop": bool(row["desktop"])}, "model"
    # 两路背景都没数据时没什么可问的，别空跑一次模型
    if screen_text or desktop_text:
        _request_judge(key, screen_text, desktop_text, latest)
    return None, "rule"


def build(now: float | None = None, view: str = "live") -> dict:
    """组装一份现场汇总；纯内存，不联网（模型的结论来自后台缓存）。

    view="live"（观众那条会话）：摘要里不放弹幕——AstrBot 的会话历史本来就有；
    view="mic"（主播那条会话）：摘要带弹幕，主播那句之外它看不到观众在说什么。
    items 两种都完整返回（排查和前端要用）。
    """
    now = time.time() if now is None else float(now)
    with _LOCK:
        events = list(_EVENTS)

    mics = [event for event in events if event["kind"] == "mic"]
    mic = mics[-1] if mics else None
    mic_active = bool(mic) and now - mic["at"] <= MIC_FRESH
    danmaku = [event for event in events
               if event["kind"] == "danmaku" and now - event["at"] <= DANMAKU_WINDOW]
    count_limit = _int_setting("live.danmaku_count", DANMAKU_MAX)
    overflow = max(0, len(danmaku) - count_limit)
    danmaku = danmaku[-count_limit:]

    screen_text, screen_at = _screen_now()
    desktop_text, desktop_at = _desktop_now()
    # 判相关性看的是「最近在聊什么」，不是单独一句话：主播那句 + 最后两条弹幕。
    # 只看一句会把「弹幕问游戏、主播刚在说别的」判成不相关。
    convo = ([mic["text"]] if mic else []) + [event["text"] for event in danmaku[-2:]]
    context_text = " / ".join(convo)[:160]
    verdicts, how = _verdicts(screen_text, desktop_text, context_text)

    items: list[dict] = []
    dropped: list[str] = []
    sources: dict[str, str] = {}

    if mic and now - mic["at"] <= DANMAKU_WINDOW:
        items.append({"id": mic["id"], "kind": "mic", "who": mic["who"],
                      "text": _clip(mic["text"], DANMAKU_CHARS), "at": round(mic["at"], 3),
                      "age": round(now - mic["at"], 1), "fresh": mic_active,
                      "priority": "normal"})

    priority = "low" if mic_active else "normal"
    for event in danmaku:
        items.append({"id": event["id"], "kind": "danmaku", "who": event["who"],
                      "text": _clip(event["text"], _int_setting("live.danmaku_chars", DANMAKU_CHARS)), "at": round(event["at"], 3),
                      "age": round(now - event["at"], 1), "fresh": now - event["at"] <= 30.0,
                      "priority": priority})
    if overflow:
        dropped.append(f"danmaku:超出 {DANMAKU_MAX} 条，丢 {overflow} 条")

    def _background(kind: str, text: str, at: float, fresh_seconds: float,
                    label: str) -> None:
        if not text:
            sources[kind] = "off"
            return
        age = now - at if at else None
        if age is None or age > fresh_seconds:
            sources[kind] = "stale"
            dropped.append(f"{kind}:过期 {age:.0f}s" if age is not None else f"{kind}:没有时间戳")
            return
        relevant = verdicts[kind] if verdicts else _rule_relevant(kind, context_text)
        if not relevant:
            sources[kind] = f"{how}-no"
            dropped.append(f"{kind}:{how} 判不相关")
            return
        sources[kind] = how
        items.append({"id": kind, "kind": kind, "who": "", "text": _clip(text, DANMAKU_CHARS),
                      "at": round(at, 3), "age": round(age, 1), "fresh": True,
                      "priority": "normal", "label": label})

    # 规则先顶着（来源写进 sources，一眼能看出这轮是谁判的）
    _background("screen", screen_text, screen_at, SCREEN_FRESH, "屏幕上")
    _background("desktop", _desktop_summary(desktop_text), desktop_at, DESKTOP_FRESH, "电脑在放")

    # ---- 固定四块：麦克风 → 弹幕 → 屏幕 → 电脑声音（没数据也留占位） ----
    blocks: list[dict] = []

    def _age_label(kind: str) -> str:
        item = next((one for one in items if one["kind"] == kind), None)
        if not item:
            return ""
        age = float(item.get("age") or 0)
        return f"（{age:.0f} 秒前）" if age >= 5 else ""

    def _add_block(kind: str, tag: str, text: str) -> None:
        text = _clip(str(text or "").strip(), BLOCK_LIMITS[kind]) or PLACEHOLDERS[kind]
        blocks.append({"kind": kind, "tag": tag, "text": text,
                       "chars": len(text), "limit": BLOCK_LIMITS[kind]})

    # 注意：**不放麦克风块**。麦克风是直连语音，那句话本身就是当前消息；
    # 再塞回上下文会让模型把自己的话当背景，出现「自己回自己」的重复回复（用户 2026-11-12 指出）。

    # 1) 弹幕
    if danmaku:
        lines_text = "；".join(
            f"{event['who']}：{_clip(event['text'], DANMAKU_CHARS)}" for event in danmaku[-3:])
        if view == "mic":
            # 主播这条会话只回主播的话；弹幕只是背景，避免同一条弹幕被两条会话各回一次
            lines_text = "（背景，主播没提起就别主动回应）" + lines_text
        # view="live" 什么抬头都不加：这块弹幕里就有当前要回的那条。
        # 以前主播一说话就加「（主播在说话，先放一边）」，模型照着指示去答麦克风那句，
        # 观众问的弹幕被带跑（2026-11-13 问题清单 #3，实测三次答非所问）。
    else:
        lines_text = ""
    _add_block("danmaku", "弹幕", lines_text)

    # 3) 屏幕
    screen_item = next((item for item in items if item["kind"] == "screen"), None)
    _add_block("screen", "屏幕", (_clip(screen_item["text"], _int_setting("live.screen_chars", SCREEN_SUMMARY_CHARS)) + _age_label("screen")) if screen_item else "")
    if screen_item is None:
        # 中台判「这句跟屏幕无关」时会把这个块整条剔掉。以前这里写一句
        # 「（屏幕识别开着，当前窗口：X；与这句无关就不展开）」把画面藏起来，
        # 结果模型只会重复「我看不到屏幕」——2026-11-14 用户要求删掉这句话。
        # 现在改成：照样给最近一次的窗口 + 画面描述（按 live.screen_chars 截断），
        # 宁可多花几十 token，也别让模型以为屏幕没在工作。
        try:
            import screen_vision

            snap = screen_vision.snapshot() or {}
        except Exception:  # noqa: BLE001 - 读不到就按没数据
            snap = {}
        app = str(snap.get("app") or "").strip()
        live_text = _clip(str(snap.get("text") or "").strip(),
                          _int_setting("live.screen_chars", SCREEN_SUMMARY_CHARS))
        if live_text:
            label = f"当前窗口：{_clip(app, 20)}；" if app else ""
            blocks[-1]["text"] = f"{label}{live_text}{_age_label('screen')}"
        else:
            blocks[-1]["text"] = _screen_placeholder()
        blocks[-1]["chars"] = len(blocks[-1]["text"])

    # 4) 电脑声音
    desktop_item = next((item for item in items if item["kind"] == "desktop"), None)
    app = _app_label()
    _add_block("desktop", f"电脑在放·{app}" if (app and desktop_item) else "电脑声音",
               (desktop_item["text"] + _age_label("desktop")) if desktop_item else "")
    if desktop_item is None:
        blocks[-1]["text"] = _desktop_placeholder()
        blocks[-1]["chars"] = len(blocks[-1]["text"])

    def _render() -> str:
        return "\n".join(f"【{block['tag']}】{block['text']}" for block in blocks)

    # 超预算时按「电脑声音 → 屏幕」的顺序退让，而不是把最后一行硬砍一半
    summary = _render()
    for kind in ("desktop", "screen"):
        if len(summary) <= _int_setting("live.total_chars", TOTAL_CHARS):
            break
        for block in blocks:
            if block["kind"] == kind:
                block["text"] = PLACEHOLDERS[kind]
                block["chars"] = len(block["text"])
                dropped.append(f"{kind}:超总预算，退成占位")
        summary = _render()
    summary = summary[: _int_setting("live.total_chars", TOTAL_CHARS)]

    return {"ok": True, "at": round(now, 3), "mic_active": mic_active,
            "items": items, "summary": summary,
            "lines": lines(), "dialog_summary": dialog_summary(),
            "blocks": blocks,
            "budget": {"chars": len(summary), "limit": _int_setting("live.total_chars", TOTAL_CHARS),
                       "per_block": dict(BLOCK_LIMITS)},
            "sources": sources, "dropped": dropped}
