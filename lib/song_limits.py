"""点歌自适应准入与公平排序。

低负载只做事件/指令幂等；待播达到 4 首或观众请求超过 12 条/分钟后，
才启用全局待播、同人待播、同人指令速率和完全重复窗口。主播、控制台和
背景歌单不受这些限制，背景歌单的同歌重试因此不会被吞。

``check`` 保留旧调用方的固定闸口；新入口使用 ``evaluate``。排序使用
``order_key``：手动优先，翻唱 600、原唱 300、背景歌单 0，等待补偿最多
600 秒，同级按到达时间和任务 ID；调用方传入的礼物价格不参与排序。
"""
from __future__ import annotations

import threading
import time

#: 待播队列上限：正常一轮直播很少超过 3 首；2026-11-15 用户要求放宽（8 → 12）
QUEUE_LIMIT = 12
#: 同一观众在窗口内最多点几首。
#: 2026-11-15 用户反馈「点歌最好别太多限制」：原来 2 首/10 分钟，柒玖小陸 连点第三首被拒
#: （日志 reason=viewer-limit）。现改成 20 首/10 分钟 —— 实际等于不限制，
#: 只留一个防止脚本刷屏的兜底上限。
VIEWER_LIMIT = 20
#: 观众频次窗口（秒）
VIEWER_WINDOW = 600.0
#: 同一首歌多久内不重复排（秒）。只去重、不拒绝（返回 duplicate 提示「不用再点」）
DUPLICATE_WINDOW = 20.0
#: 主播本人：来源也是 douyin，但不该被观众的闸口卡住
HOST_USERS = ("主播",)
#: 只卡这些来源；其余来源是主播自己按的
VIEWER_SOURCES = ("douyin",)

_lock = threading.Lock()
_recent: dict[str, float] = {}
_hits: dict[str, list[float]] = {}
_RECENT_CAP = 512
_HITS_CAP = 2048


def is_viewer(source: str, user: str) -> bool:
    """这条点歌算不算「观众点的」：算才套队列满/频次闸口。"""
    return (str(source or "").strip().lower() in VIEWER_SOURCES
            and str(user or "").strip() not in HOST_USERS)


HIGH_LOAD_PENDING = 4
HIGH_LOAD_RATE = 12.0
VIEWER_PENDING_LIMIT = 2
VIEWER_COMMAND_LIMIT = 6
COMMAND_WINDOW = 60.0


def evaluate(context: dict) -> dict:
    """按当前负载决定是否准入；本函数不记账，也不修改任何业务状态。"""
    ts = float(context.get("now", time.monotonic()))
    event_id = str(context.get("event_id") or "")
    command_id = str(context.get("command_id") or "")
    if event_id and event_id in set(context.get("seen_event_ids") or ()):
        return {"ok": True, "duplicate": True, "reason": "event-duplicate",
                "note": "这条事件已经受理过，不重复排队"}
    if command_id and command_id in set(context.get("seen_command_ids") or ()):
        return {"ok": True, "duplicate": True, "reason": "command-duplicate",
                "note": "这条指令已经受理过，不重复排队"}
    queue_len = max(0, int(context.get("queue_len") or 0))
    request_rate = max(0.0, float(context.get("request_rate") or 0.0))
    high_load = queue_len >= HIGH_LOAD_PENDING or request_rate > HIGH_LOAD_RATE
    verdict = {"ok": True, "duplicate": False, "high_load": high_load}
    if not context.get("guarded", True) or not high_load:
        return verdict
    if queue_len >= QUEUE_LIMIT:
        return verdict | {"ok": False, "reason": "queue-full",
                          "retry_condition": f"pending<{QUEUE_LIMIT}",
                          "note": f"待播已经排了 {queue_len} 首（上限 {QUEUE_LIMIT}），等有歌唱完再点"}
    viewer_pending = max(0, int(context.get("viewer_pending") or 0))
    if viewer_pending >= VIEWER_PENDING_LIMIT:
        return verdict | {"ok": False, "reason": "viewer-pending",
                          "retry_condition": f"viewer-pending<{VIEWER_PENDING_LIMIT}",
                          "note": f"你已有 {viewer_pending} 首待播，等自己的歌少于 {VIEWER_PENDING_LIMIT} 首再点"}
    viewer_key = str(context.get("viewer_key") or "")
    recent = [hit for hit in _hits.get(viewer_key, ()) if ts - hit < COMMAND_WINDOW]
    if len(recent) >= VIEWER_COMMAND_LIMIT:
        retry_after = max(0.0, COMMAND_WINDOW - (ts - min(recent)))
        return verdict | {"ok": False, "reason": "viewer-rate",
                          "retry_condition": "viewer-rate<6/min",
                          "retry_after": retry_after,
                          "note": f"点歌太频繁，约 {max(1, int(retry_after + 0.999))} 秒后再试"}
    song_key = str(context.get("song_key") or "")
    last = _recent.get(song_key) if song_key else None
    if last is not None and ts - last < DUPLICATE_WINDOW:
        retry_after = max(0.0, DUPLICATE_WINDOW - (ts - last))
        song = str(context.get("song") or song_key)
        return verdict | {"duplicate": True, "reason": "just-requested",
                          "retry_condition": "duplicate-window-elapsed",
                          "retry_after": retry_after,
                          "note": f"《{song}》{int(DUPLICATE_WINDOW)} 秒内刚点过，这次不重复排"}
    return verdict


def order_key(item: dict, now: float | None = None) -> tuple:
    """手动优先，其后按模式分和最多十分钟的等待补偿排序。"""
    ts = time.time() if now is None else float(now)
    source = str(item.get("source") or "").strip().lower()
    mode = str(item.get("mode") or "original").strip().lower()
    base = 0 if source == "ambient" else (600 if mode == "cover" else 300)
    try:
        at = float(item.get("at") or ts)
    except (TypeError, ValueError):
        at = ts
    age = min(max(0.0, ts - at), 600.0)
    return (0 if item.get("manual") else 1, -(base + age), at,
            str(item.get("queue_item_id") or ""))


def check(song_key: str, viewer_key: str, queue_len: int, guarded: bool,
          song: str = "", now: float | None = None) -> dict | None:
    """放行返回 None；拦下返回 {ok, reason, note}。

    同一首歌刚点过返回 ok=True + duplicate=True（和 queue.submit 原有的
    「已在队列」一个口径，界面显示「不用再点」而不是报错）。
    """
    ts = time.monotonic() if now is None else float(now)
    with _lock:
        # 先判「是不是观众点的」：不是观众（主播/控制台/背景歌单/脚本）直接放行。
        # 以前同歌去重写在这个判断前面，结果背景歌单单曲循环补同一首也被挡：
        # 播完 → 补歌 → 「30 秒内刚点过」→ 停在那里，过 30 秒才又响
        # （2026-11-10 用户反馈「循环播完就停了」）。
        if not guarded:
            return None
        last = _recent.get(song_key or "")
        if song_key and last is not None and ts - last < DUPLICATE_WINDOW:
            return {"ok": True, "duplicate": True, "reason": "just-requested",
                    "note": f"《{song or song_key}》{int(DUPLICATE_WINDOW)} 秒内刚点过，这次不重复排"}
        if queue_len >= QUEUE_LIMIT:
            return {"ok": False, "reason": "queue-full",
                    "note": f"待播已经排了 {queue_len} 首（上限 {QUEUE_LIMIT}），这首先不进"}
        recent = [hit for hit in _hits.get(viewer_key or "", ()) if ts - hit < VIEWER_WINDOW]
        if len(recent) >= VIEWER_LIMIT:
            return {"ok": False, "reason": "viewer-limit",
                    "note": f"{int(VIEWER_WINDOW // 60)} 分钟内已经点了 {len(recent)} 首，等放完再点"}
    return None


def remember(song_key: str, viewer_key: str, now: float | None = None) -> None:
    """真正排上去了才记一笔；被拒绝的请求不占名额。"""
    ts = time.monotonic() if now is None else float(now)
    with _lock:
        if song_key:
            _recent[song_key] = ts
            if len(_recent) > _RECENT_CAP:
                for key, at in list(_recent.items()):
                    if ts - at >= DUPLICATE_WINDOW:
                        _recent.pop(key, None)
        if viewer_key:
            hits = [hit for hit in _hits.get(viewer_key, ()) if ts - hit < VIEWER_WINDOW]
            hits.append(ts)
            _hits[viewer_key] = hits
            if len(_hits) > _HITS_CAP:
                for key, values in list(_hits.items()):
                    if not values or ts - values[-1] >= VIEWER_WINDOW:
                        _hits.pop(key, None)


def reset() -> None:
    """测试用：清空两个窗口。"""
    with _lock:
        _recent.clear()
        _hits.clear()
