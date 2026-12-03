"""直播间好感度：UID 隔离档案，互动事实与计分分开持久化。

- chat：事实逐条计数，每天最多前 200 条计分
- gift：每电池 +0.1，单次封顶 50 分
- song / sing：各 +0.5
- enter：同 session 同一天只另记 reentries；新 session 或跨天才增 visits
"""
from __future__ import annotations

import contextlib
import json
import os
import threading
import time

from lib.identity import viewer_key as make_viewer_key

HERE = os.path.dirname(os.path.abspath(__file__))
FILE = os.path.join(HERE, "data", "affinity.json")
LOCK_FILE = os.path.join(HERE, "data", "affinity.lock")
_lock = threading.RLock()

CHAT_SCORE = 0.5
GIFT_SCORE_PER_BATTERY = 0.1
GIFT_SCORE_CAP = 50.0
MINUTE_SCORE = 0.05
SONG_SCORE = 0.5
SING_SCORE = 0.5
DAY_SCORE = 0.0
CAP_CHAT_PER_DAY = 200
ONLINE_GAP_SECONDS = 600

LEVELS = (
    (800, "铁粉"),
    (300, "亲近"),
    (120, "熟悉"),
    (30, "眼熟"),
    (0, "陌生"),
)
SESSION_SCORE = 200.0


@contextlib.contextmanager
def _process_lock():
    os.makedirs(os.path.dirname(LOCK_FILE), exist_ok=True)
    with open(LOCK_FILE, "a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0, os.SEEK_END)
                if handle.tell() == 0:
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


def _load() -> dict:
    try:
        with open(FILE, encoding="utf-8-sig") as handle:
            data = json.load(handle)
    except FileNotFoundError:
        return {}
    if not isinstance(data, dict):
        raise TypeError(f"好感度档案必须是 JSON 对象：{FILE}")
    return data


def _save(data: dict) -> None:
    from lib import jsonio

    os.makedirs(os.path.dirname(FILE), exist_ok=True)
    if not jsonio.write_json(FILE, data):
        raise OSError(f"好感度写盘失败：{FILE}")


def make_key(user: str, platform: str = "", user_id: str = "") -> str:
    return make_viewer_key(platform, user_id)


def split_key(key: str) -> tuple:
    key = str(key or "")
    if ":" in key:
        platform, name = key.split(":", 1)
        return platform, name
    return "", key


def find_key(user: str, platform: str = "", user_id: str = "") -> str:
    key = make_key(user, platform, user_id)
    if not key:
        return ""
    with _lock, _process_lock():
        data = _load()
    return key if key in data else ""


def search_names(query: str, limit: int = 5) -> list[dict]:
    import matcher
    try:
        from rapidfuzz import fuzz
    except ImportError:
        fuzz = None
    target = matcher.normalize(query)
    if not target:
        return []

    def _py(text_value: str) -> str:
        import re as _re
        return _re.sub(r"[^a-z0-9]", "", matcher.pinyin_key(text_value) or "")

    target_py = _py(query)
    with _lock, _process_lock():
        data = _load()
    best: dict[str, dict] = {}
    for key, item in data.items():
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or split_key(key)[1] or "").strip()
        norm = matcher.normalize(name)
        if len(norm) < 2:
            continue
        if norm == target:
            score = 1.0
        else:
            name_py = _py(name)
            if target_py and name_py and target_py == name_py:
                score = 1.0
            elif target in norm or norm in target:
                score = 0.9
            elif target_py and name_py and (target_py in name_py or name_py in target_py):
                score = 0.8
            elif fuzz is not None:
                score = fuzz.ratio(target, norm) / 100.0
            else:
                score = 0.0
        if score < 0.6:
            continue
        row = {"name": name, "score": round(score, 2),
               "level": item.get("level") or level_of(float(item.get("score") or 0)),
               "value": round(float(item.get("score") or 0), 1),
               "chat": int(item.get("chat") or 0)}
        old = best.get(norm)
        if old is None or (row["score"], row["value"]) > (old["score"], old["value"]):
            best[norm] = row
    return sorted(best.values(), key=lambda r: (-r["score"], -r["value"]))[:max(1, int(limit))]


def _battery_of(item: dict) -> int:
    return int(item.get("gift_battery") or 0)


def level_of(score: float) -> str:
    for threshold, name in LEVELS:
        if score >= threshold:
            return name
    return "陌生"


def _snapshot(user: str, key: str, item: dict | None, *, event_id: str = "",
              session_id: str = "", accepted_enter: bool = False,
              duplicate_event: bool = False, is_first_visit: bool = False) -> dict:
    item = item if isinstance(item, dict) else {}
    known = bool(item)
    count_known = bool(item.get("visit_count_known")) if known else False
    score = float(item.get("score") or 0.0)
    return {
        "known": known,
        "viewer_key": key,
        "event_id": event_id,
        "session_id": session_id,
        "accepted_enter": accepted_enter,
        "duplicate_event": duplicate_event,
        "is_first_visit": is_first_visit,
        "visit_count_known": count_known,
        "visits": int(item.get("visits") or 0) if count_known else None,
        "reentries": int(item.get("reentries") or 0) if count_known else None,
        "first_enter": item.get("first_enter") if count_known else None,
        "last_enter": item.get("last_enter"),
        "first": item.get("first"),
        "last": item.get("last"),
        "last_day": item.get("last_day"),
        "days": int(item.get("days") or 0),
        "chat": int(item.get("chat") or 0),
        "gift_battery": _battery_of(item),
        "songs": int(item.get("songs") or 0),
        "sings": int(item.get("sings") or 0),
        "score": score,
        "level": item.get("level") or level_of(score),
        "name": item.get("name") or user,
        "user": user,
    }


def record(user: str, kind: str, uid: str = "", value: float = 0, source: str = "douyin", *,
           viewer_key: str = "", event_id: str = "", session_id: str = "", ts=None,
           **legacy) -> dict:
    """落一条互动事实并返回本次快照；旧 amount/now/platform/user_id 调用仍可映射。"""
    if "amount" in legacy:
        value = legacy["amount"]
    if "now" in legacy and ts is None:
        ts = legacy["now"]
    source = str(legacy.get("platform") or source or "douyin").strip().lower()
    uid = str(legacy.get("user_id") or uid or "").strip()
    kind = str(kind or "chat").strip().lower()
    event_id = str(event_id or "").strip()
    session_id = str(session_id or "").strip()
    display_name = str(user or "").strip()
    key = str(viewer_key or make_viewer_key(source, uid)).strip()
    now = float(ts if ts is not None else time.time())
    day = time.strftime("%Y-%m-%d", time.localtime(now))
    if not key:
        return _snapshot(display_name, "", None, event_id=event_id, session_id=session_id)

    with _lock, _process_lock():
        data = _load()
        item = data.get(key)
        processed = item.get("processed_event_ids") if isinstance(item, dict) else []
        if not isinstance(processed, list):
            processed = []
        if event_id and event_id in processed:
            return _snapshot(display_name, key, item, event_id=event_id,
                             session_id=session_id, duplicate_event=True)
        is_new = not isinstance(item, dict)
        item = dict(item or {})
        if is_new:
            item.update({"visit_count_known": True, "visits": 0, "reentries": 0})
        score = float(item.get("score") or 0.0)
        last = float(item.get("last") or 0.0)
        if last and 0 < now - last <= ONLINE_GAP_SECONDS:
            score += (now - last) / 60.0 * MINUTE_SCORE
        if str(item.get("last_day") or "") != day:
            score += DAY_SCORE
            item["last_day"] = day
            item["days"] = int(item.get("days") or 0) + 1
            item["day_chat"] = 0

        accepted_enter = False
        is_first_visit = False
        if kind == "chat":
            item["chat"] = int(item.get("chat") or 0) + 1
            day_chat = int(item.get("day_chat") or 0) + 1
            item["day_chat"] = day_chat
            if day_chat <= CAP_CHAT_PER_DAY:
                score += CHAT_SCORE
        elif kind == "enter":
            previous_day = time.strftime("%Y-%m-%d", time.localtime(float(item["last_enter"]))) \
                if item.get("last_enter") else ""
            accepted_enter = not previous_day or session_id != str(item.get("enter_session") or "") \
                or previous_day != day
            if accepted_enter:
                is_first_visit = bool(item.get("visit_count_known")) and not item.get("first_enter")
                item["visits"] = int(item.get("visits") or 0) + 1
                item["enter_session"] = session_id
                item["last_enter"] = now
                if is_first_visit:
                    item["first_enter"] = now
            else:
                item["reentries"] = int(item.get("reentries") or 0) + 1
        elif kind == "gift":
            battery = max(0, round(float(value or 0)))
            item["gift_battery"] = int(item.get("gift_battery") or 0) + battery
            score += min(GIFT_SCORE_CAP, battery * GIFT_SCORE_PER_BATTERY)
        elif kind == "song":
            item["songs"] = int(item.get("songs") or 0) + 1
            score += SONG_SCORE
        elif kind == "sing":
            item["sings"] = int(item.get("sings") or 0) + 1
            score += SING_SCORE

        item.update({
            "name": display_name or item.get("name") or "",
            "platform": source,
            "score": round(score, 2),
            "level": level_of(score),
            "first": float(item.get("first") or now),
            "last": now,
        })
        if event_id:
            history = list(processed)
            history.append(event_id)
            item["processed_event_ids"] = history[-1024:]
        data[key] = item
        _save(data)
    return _snapshot(display_name, key, item, event_id=event_id, session_id=session_id,
                     accepted_enter=accepted_enter, is_first_visit=is_first_visit)


def snapshot(user: str, platform: str = "", user_id: str = "") -> dict:
    key = make_key(user, platform, user_id)
    if not key:
        return _snapshot(user, "", None)
    with _lock, _process_lock():
        item = _load().get(key) or {}
    return _snapshot(user, key, item)


def snapshot_from(name: str, item: dict) -> dict:
    snap = _snapshot(item.get("name") or split_key(name)[1], name, item)
    return {"user": snap["user"], "score": snap["score"], "level": snap["level"],
            "chat": snap["chat"], "gift_battery": snap["gift_battery"], "last": snap["last"]}


def top(limit: int = 10) -> list:
    with _lock, _process_lock():
        data = _load()
    rows = [snapshot_from(name, item) for name, item in data.items() if isinstance(item, dict)]
    rows.sort(key=lambda r: r.get("score", 0), reverse=True)
    return rows[:max(1, int(limit))]


def hint_for(user: str, platform: str = "", user_id: str = "", *, item: dict | None = None) -> str:
    item = snapshot(user, platform, user_id) if item is None else item
    level = item.get("level") or "陌生"
    days = int(item.get("days") or 0)
    chat = int(item.get("chat") or 0)
    if not days and not chat:
        return ""
    bits = []
    today = time.strftime("%Y-%m-%d")
    first = float(item.get("first_enter") or 0.0)
    last = float(item.get("last_enter") or 0.0)
    first_day = time.strftime("%Y-%m-%d", time.localtime(first)) if first else ""
    last_enter_day = time.strftime("%Y-%m-%d", time.localtime(last)) if last else ""
    if first_day == today:
        bits.append("今天头一回来")
    elif last_enter_day == today:
        bits.append("今天已经来过")
    elif last_enter_day:
        try:
            gap = (time.mktime(time.strptime(today, "%Y-%m-%d"))
                   - time.mktime(time.strptime(last_enter_day, "%Y-%m-%d"))) / 86400
            if 0 < gap <= 7:
                bits.append(f"上次来是 {int(gap)} 天前")
            elif gap > 7:
                bits.append("有一阵没来了")
        except (ValueError, OverflowError):
            pass
    if days > 1:
        bits.append(f"累计活跃 {days} 天")
    visits = item.get("visits") if item.get("visit_count_known") else None
    if visits is not None and visits > 1:
        bits.append(f"进过 {visits} 趟直播间")
    if chat:
        bits.append(f"发过 {chat} 条弹幕")
    return f"（{user}：{'，'.join(bits)}，当前算{level}）" if bits else ""


TRANSFER_FORMAT = "livingmemory"
TRANSFER_SCHEMA_VERSION = 2


def _describe(user: str, item: dict) -> str:
    score = float(item.get("score") or 0.0)
    level = item.get("level") or level_of(score)
    chat = int(item.get("chat") or 0)
    gift = _battery_of(item)
    parts = [f"{user} 在直播间是{level}，好感度 {score:.1f} 分", f"互动 {chat} 次"]
    if gift:
        parts.append(f"送过 {gift} 电池的礼物")
    return "，".join(parts) + "。"


MIGRATION_FIELDS = (
    "name", "platform", "score", "level", "first", "last", "first_enter", "last_enter",
    "days", "visits", "visit_count_known", "reentries", "chat", "gift_battery",
    "songs", "sings", "enter_session", "last_day", "day_chat", "processed_event_ids",
)


def export_payload() -> dict:
    with _lock, _process_lock():
        data = _load()
    records = []
    for key, item in data.items():
        if not isinstance(item, dict):
            continue
        snap = _snapshot(str(item.get("name") or ""), key, item)
        score = float(item.get("score") or 0.0)
        metadata = {"viewer_key": key, "user": split_key(key)[1]}
        for field in MIGRATION_FIELDS:
            if field in {"first_enter", "last_enter", "visits", "visit_count_known", "reentries"}:
                metadata[field] = snap.get(field)
            else:
                metadata[field] = item.get(field)
        metadata["name"] = item.get("name") or snap["name"]
        metadata["platform"] = item.get("platform") or split_key(key)[0]
        metadata["score"] = score
        metadata["level"] = item.get("level") or level_of(score)
        records.append({
            "content": _describe(key, item),
            "importance": round(min(1.0, max(0.0, score / 600.0)), 3),
            "session_id": "douyin_live",
            "persona_id": "蓝色大肥鱼",
            "metadata": metadata,
        })
    return {"format": TRANSFER_FORMAT, "schema_version": TRANSFER_SCHEMA_VERSION,
            "exported_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "memory_count": len(records), "memories": records}


def export_file(path: str | None = None) -> str:
    payload = export_payload()
    target = path or os.path.join(os.path.dirname(FILE),
                                  "affinity_export_" + time.strftime("%Y%m%d-%H%M%S") + ".json")
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
    return target


def import_payload(payload: dict) -> dict:
    records = []
    if isinstance(payload, dict):
        records = payload.get("memories") or payload.get("items") or []
    elif isinstance(payload, list):
        records = payload
    merged = 0
    conflicts = []
    with _lock, _process_lock():
        data = _load()
        for record_item in records:
            if not isinstance(record_item, dict):
                conflicts.append({"reason": "invalid_record"})
                continue
            meta = record_item.get("metadata") if isinstance(record_item.get("metadata"), dict) else {}
            key = str(meta.get("viewer_key") or record_item.get("viewer_key") or "").strip()
            if not key:
                conflicts.append({"reason": "missing_viewer_key",
                                  "name": meta.get("name") or meta.get("user") or record_item.get("user") or ""})
                continue
            item = {field: meta[field] for field in MIGRATION_FIELDS if field in meta}
            data[key] = item
            merged += 1
        if merged:
            _save(data)
    return {"merged": merged, "conflicts": conflicts}
