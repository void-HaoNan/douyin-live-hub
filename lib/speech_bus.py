"""唯一说话调度器：解说、主动聊天、空闲气泡都从这里排队，一次只说一句。

为什么要合并：三个模块各有自己的节拍器和播放调用，互不知道对方刚说完，
叠起来就是每十几秒一句；调倍数只是把三个节拍器一起放慢。

调度器做五件事：
1. 统一名字：cold / recall / engage / proactive 都按 proactive 处理
2. 排队：同一时刻只有一条在说，按优先级取（解说 > 接话 > 空闲）
3. 真实结果：只有 completed 才记「说过」；failed / preempted / unavailable 分开记
4. 关闭与取消：chat.recall 关掉、间隔为 0 或调用 cancel() 时不再排队/播放
5. 待处理有寿命：过期的直接丢，不反复回队

优先级沿用语料库里的 policy：BUBBLE_VIEWER 以上的（观众回复）不经过这里，
那是插件自己的播放链路，这边只管「主动发声」。
"""
from __future__ import annotations

import threading
import time

from lib import policy, reply_performance, settings

MAX_PENDING = 2
DEDUPE_SECONDS = 120.0
#: 待处理最多等这么久；主动发言错过了当下语境就不该再补播。
PENDING_TTL = 120.0
RESULTS = ("completed", "failed", "preempted", "unavailable")

_LOCK = threading.Lock()
_PENDING: list[dict] = []
_HISTORY: list[tuple[float, str]] = []
_STATE = {"last_text": "", "last_at": 0.0, "spoken": 0, "shown": 0,
          "dropped": 0, "running": False, "last_result": "", "last_error": "",
          "results": {name: 0 for name in RESULTS}}
_STOP = threading.Event()
_THREAD: threading.Thread | None = None
_PRINTER = {"fn": print}
_GEN = 0


def _source(source: str) -> str:
    """把各模块的叫法收成仲裁用的规范名字。"""
    try:
        import speech_arbiter

        return speech_arbiter.canonical(source)
    except Exception:  # noqa: BLE001 - 仲裁不可用时保持原样
        return str(source or "").strip()


def _is_proactive(source: str) -> bool:
    return _source(source) == "proactive"


def _proactive_enabled() -> bool:
    """主动发言的唯一开关与间隔：chat.recall 打开且 effective().active_gap > 0。"""
    try:
        if not bool(settings.get("chat.recall", True)):
            return False
        try:
            gap = reply_performance.effective().get("active_gap")
        except Exception:  # noqa: BLE001 - 读不到就退回原始间隔
            gap = None
        if gap is None:
            gap = settings.get("chat.min_gap", 45)
        return float(gap or 0) > 0
    except Exception:  # noqa: BLE001 - 设置读不到按旧行为开着
        return True


def _is_duplicate(text: str, now: float) -> bool:
    key = text.strip()
    if not key:
        return True
    for stamp, old in _HISTORY:
        if now - stamp <= DEDUPE_SECONDS and old == key:
            return True
    return False


def _notify(item: dict, result: str) -> None:
    callback = item.get("on_result")
    if callback is None:
        return
    try:
        callback(result)
    except Exception as error:  # noqa: BLE001 - 回调坏了不能影响调度
        _PRINTER["fn"](f"[说话调度] 结果回调失败：{str(error)[:60]}")


def _finish_spoken(item: dict, result: str) -> None:
    """只按真实播放结果记账；completed 才 mark、写历史、spoken+1。"""
    if result not in RESULTS:
        result = "failed"
    text = item["text"]
    source = _source(item.get("source"))
    with _LOCK:
        results = _STATE.setdefault("results", {name: 0 for name in RESULTS})
        results[result] = int(results.get(result) or 0) + 1
        _STATE["last_result"] = result
        if result == "completed":
            now = time.time()
            _STATE["last_text"] = text
            _STATE["last_at"] = now
            _STATE["spoken"] = int(_STATE["spoken"] or 0) + 1
            _HISTORY.append((now, text))
            del _HISTORY[:-40]
        else:
            _STATE["last_error"] = result
    if result == "completed":
        try:
            from lib import speech_gate

            speech_gate.mark(source)
        except Exception:  # noqa: BLE001, S110 - 记账失败不影响已经说完的事实
            pass
    _notify(item, result)


def _finish_text(item: dict, shown: bool) -> None:
    """text-only 只写气泡；shown 单独计数，不冒充 spoken。"""
    with _LOCK:
        if shown:
            _STATE["shown"] = int(_STATE["shown"] or 0) + 1
        else:
            _STATE["last_error"] = "气泡失败"
    _notify(item, "completed" if shown else "failed")


def _drop(item: dict, result: str = "unavailable") -> None:
    if item.get("speak"):
        _finish_spoken(item, result)
    else:
        _finish_text(item, False)


def request(text: str, source: str, prio: int = policy.BUBBLE_WELCOME,
            speak: bool = True, ttl: int | None = None,
            on_result=None) -> bool:
    """请求说一句。返回是否被接受（被冷却/重复/关闭挡掉时返回 False）。"""
    value = str(text or "").strip()
    if not value:
        return False
    source = _source(source)
    if _is_proactive(source) and not _proactive_enabled():
        with _LOCK:
            _STATE["dropped"] = int(_STATE["dropped"] or 0) + 1
        return False
    now = time.time()
    if not speak:
        # 只出字的那种：被更高优先级的车泡占着就别排队（保持原来的优先级语义）
        try:
            import bubble as _bubble

            if _bubble.busy_with(min_prio=policy.BUBBLE_VIEWER):
                _STATE["dropped"] = int(_STATE["dropped"] or 0) + 1
                return False
        except Exception:  # noqa: BLE001, S110 - 读不到气泡状态就照常排队
            pass
    replaced = []
    evicted = []
    with _LOCK:
        if _is_duplicate(value, now) or any(item["text"] == value for item in _PENDING):
            _STATE["dropped"] = int(_STATE["dropped"] or 0) + 1
            return False
        # 同一来源只留最新一条：避免解说攒一堆过时画面
        replaced = [item for item in _PENDING if item["source"] == source]
        _PENDING[:] = [item for item in _PENDING if item["source"] != source]
        if len(_PENDING) >= MAX_PENDING:
            _PENDING.sort(key=lambda item: item["prio"])   # 低优先级先丢
            evicted.append(_PENDING.pop(0))
        _PENDING.append({"text": value, "source": source, "prio": int(prio),
                         "speak": bool(speak), "ttl": ttl, "at": now,
                         "on_result": on_result})
        _PENDING.sort(key=lambda item: -item["prio"])
    for item in replaced + evicted:
        _drop(item)
    return True


def _take() -> dict | None:
    with _LOCK:
        if not _PENDING:
            return None
        return _PENDING.pop(0)


def _put_back(item: dict) -> None:
    with _LOCK:
        _PENDING.append(item)
        _PENDING.sort(key=lambda one: -one["prio"])


def _say(item: dict, generation: int | None = None) -> str:
    """真正说出去：语音走后端播放器，纯文字只写气泡；返回真实结果。"""
    text = item["text"]
    source = _source(item.get("source"))
    printer = _PRINTER["fn"]
    printer(f"[说话调度] {source}：{text}")
    if item["speak"]:
        if generation is None:
            generation = _GEN
        try:
            import commentary_voice

            result = commentary_voice.speak(text, printer, kind=source)
        except Exception as error:  # noqa: BLE001 - 播放失败不能让调度器停
            printer(f"[说话调度] 播放失败：{str(error)[:80]}")
            result = "failed"
        if generation != _GEN:
            result = "preempted"
        _finish_spoken(item, result)
        return result
    try:
        import bubble

        ok = bubble.show(text, prio=item["prio"], ttl=item.get("ttl"), source=source)
        _finish_text(item, ok is not False)
        return "completed" if ok is not False else "failed"
    except Exception as error:  # noqa: BLE001 - 气泡失败同理
        printer(f"[说话调度] 气泡失败：{str(error)[:80]}")
        _finish_text(item, False)
        return "failed"


def _tick_once(now: float | None = None) -> bool:
    """处理一条待说内容；返回是否取到了条目（测试和循环共用）。"""
    item = _take()
    if item is None:
        return False
    generation = _GEN
    now = time.time() if now is None else now
    source = _source(item.get("source"))
    proactive = source == "proactive"
    if now - float(item.get("at") or 0.0) > PENDING_TTL:
        _drop(item)
        return True
    if proactive and not _proactive_enabled():
        _drop(item)
        return True
    try:
        from lib import speech_gate

        allowed = speech_gate.allow(source)
    except Exception:  # noqa: BLE001 - 闸门不可用就按旧行为
        allowed = True
    if not allowed:
        if proactive:
            # 错过当下语境的主动发言不补播，也不反复回队
            _drop(item)
            return True
        _put_back(item)
        return False
    try:
        import speech_arbiter

        holder = speech_arbiter.state().get("holder")
    except Exception:  # noqa: BLE001 - 仲裁不可用就别卡着
        holder = ""
    if holder and holder != "idle":
        if proactive:
            # 主播和观众优先：主动发言让路，不反复回队
            _drop(item)
            return True
        _put_back(item)
        return False
    if generation != _GEN:
        _drop(item, "preempted")
        return True
    _say(item, generation)
    return True


def _loop() -> None:
    printer = _PRINTER["fn"]
    while not _STOP.is_set():
        try:
            if not _tick_once():
                _STOP.wait(0.3)
                continue
        except Exception as error:  # noqa: BLE001 - 调度线程不能死
            printer(f"[说话调度] 异常：{str(error)[:80]}")
            _STOP.wait(0.5)


def start(printer=print) -> None:
    global _THREAD
    _PRINTER["fn"] = printer
    _STOP.clear()
    _STATE["running"] = True
    if _THREAD and _THREAD.is_alive():
        return
    _THREAD = threading.Thread(target=_loop, daemon=True)
    _THREAD.start()


def cancel(source: str | None = None) -> int:
    """取消待处理（source=None 全部）并停止当前主动播放；不碰 mic / viewer。"""
    global _GEN
    target = _source(source) if source is not None else None
    with _LOCK:
        _GEN += 1
        if target is None:
            removed = list(_PENDING)
            _PENDING.clear()
        else:
            removed = [item for item in _PENDING if item["source"] == target]
            _PENDING[:] = [item for item in _PENDING if item["source"] != target]
    if target in (None, "proactive"):
        try:
            import speech_arbiter

            speech_arbiter.cancel("proactive")
        except Exception:  # noqa: BLE001, S110 - 取消失败也要清掉队列
            pass
    for item in removed:
        _drop(item)
    return len(removed)


def stop() -> None:
    _STOP.set()
    _STATE["running"] = False
    cancel(None)


def state() -> dict:
    with _LOCK:
        return {"pending": [item["text"][:20] for item in _PENDING],
                "pending_count": len(_PENDING), "spoken": _STATE.get("spoken", 0),
                "shown": _STATE.get("shown", 0), "dropped": _STATE.get("dropped", 0),
                "last_text": _STATE.get("last_text", ""),
                "last_result": _STATE.get("last_result", ""),
                "last_error": _STATE.get("last_error", ""),
                "results": {name: int((_STATE.get("results") or {}).get(name) or 0)
                            for name in RESULTS},
                "running": _STATE.get("running", False)}
