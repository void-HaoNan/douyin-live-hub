from __future__ import annotations

import hashlib
import json

from lib.identity import viewer_key


def _payload_hash(value) -> str:
    excluded = {"event_id", "dedup_status", "ts", "payload_hash", "_native_id", "_fingerprint"}
    if isinstance(value, dict):
        value = {key: item for key, item in value.items() if key not in excluded}
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_event(raw: dict, native_id: str = "", fingerprint=None) -> dict:
    if not isinstance(raw, dict):
        raise TypeError("事件必须是 dict")
    event = dict(raw)
    platform = str(event.get("source") or "douyin").strip().lower()
    kind = str(event.get("type") or "chat").strip().lower()
    uid = str(event.get("user_id") or event.get("uid") or "").strip()
    native_id = str(native_id or event.get("_native_id") or "").strip()
    event["source"] = platform
    event["type"] = kind
    event["user_id"] = uid
    event["viewer_key"] = viewer_key(platform, uid)
    if native_id:
        event["event_id"] = f"{platform}:{kind}:{native_id}"
        event["dedup_status"] = "native"
    elif event.get("event_id"):
        event["event_id"] = str(event["event_id"])
        event["dedup_status"] = str(event.get("dedup_status") or "native")
    else:
        event["event_id"] = f"{platform}:{kind}:sha256:{_payload_hash(fingerprint if fingerprint is not None else event)}"
        event["dedup_status"] = "hash"
    event["payload_hash"] = _payload_hash(fingerprint if fingerprint is not None else event)
    if kind == "gift":
        unit = max(0, int(event.get("unit_value") or event.get("price") or 0))
        quantity = max(1, int(event.get("quantity") or event.get("count") or 1))
        event["unit_value"] = unit
        event["quantity"] = quantity
        event["count"] = quantity
        event["price"] = unit
        event["total_value"] = unit * quantity
    return event


class EventDeduplicator:
    def __init__(self):
        self._seen: dict[str, tuple[str, str]] = {}

    def mark(self, event: dict) -> str:
        event_id = str(event.get("event_id") or "")
        payload_hash = _payload_hash(event)
        if not event_id:
            raise ValueError("缺少 event_id")
        previous = self._seen.get(event_id)
        if previous is None:
            self._seen[event_id] = (payload_hash, str(event.get("dedup_status") or "native"))
            return "new"
        if previous[0] != payload_hash:
            raise ValueError(f"event_id 内容冲突：{event_id}")
        if previous[1] == "hash":
            return "ambiguous"
        return "duplicate"
