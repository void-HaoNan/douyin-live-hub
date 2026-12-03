"""主动发声的全局闸门：三条主动发声路径共用一个冷却。

问题：解说（screen_vision）、主动聊天（fun_recall）、空闲气泡（idle_bubble）
各有一套节拍，互不知道对方刚说完，叠起来就是每十几秒一句。

做法：谁要主动开口，先问闸门「现在能说吗」；说完记一笔。
间隔只认 ``lib.reply_performance.effective()["active_gap"]``——那里已经乘过
说话频率倍数，这里不再乘第二次。开关和 0 间隔也在同一处判定。

被动回复（弹幕、麦克风）不走这里——观众问话必须回。
"""
from __future__ import annotations

import threading
import time

_LOCK = threading.Lock()
_STATE = {"last_at": 0.0, "last_source": ""}


def _gap() -> float:
    """当前要求的最小静默间隔（秒），只消费统一主动状态里的最终值。"""
    try:
        from lib import reply_performance

        return max(0.0, float(reply_performance.effective()["active_gap"]))
    except Exception:  # noqa: BLE001 - 读不到统一状态就按关闭处理
        return 0.0


def allow(source: str = "", now: float | None = None) -> bool:
    """现在能不能主动开口。"""
    now = time.time() if now is None else now
    with _LOCK:
        gap = _gap()
        if gap <= 0:
            return False
        return now - float(_STATE["last_at"] or 0.0) >= gap


def mark(source: str = "", now: float | None = None) -> None:
    """记一笔：刚刚主动说过话。"""
    now = time.time() if now is None else now
    with _LOCK:
        _STATE["last_at"] = now
        _STATE["last_source"] = str(source or "")


def state() -> dict:
    with _LOCK:
        last = float(_STATE["last_at"] or 0.0)
        return {"last_at": last, "since": (time.time() - last) if last else None,
                "last_source": _STATE["last_source"], "gap": _gap()}
