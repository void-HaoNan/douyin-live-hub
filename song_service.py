from __future__ import annotations

import hashlib
import json
import time

from lib import settings as default_settings
from lib import song_intent, song_limits, song_watch
from lib.identity import new_id, viewer_key
from lib.song_ledger import SongLedger


def _stable_hash(value: dict) -> str:
    payload = {key: item for key, item in value.items()
               if key not in ("queue_item_id", "at", "payload_hash")}
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SongService:
    def __init__(self, ledger: SongLedger, queue, settings=default_settings, notice=None):
        self.ledger = ledger
        self.queue = queue
        self.settings = settings
        self.notice = notice

    def _cost(self) -> int:
        cost = int(self.settings.get("song.cost") or 0)
        if cost < 1:
            raise ValueError("唱歌费用必须大于 0")
        return cost

    def _balance(self, key: str) -> dict:
        return self.ledger.balance(key) if key else {"available": 0, "reserved": 0, "remainder": 0}

    @staticmethod
    def _note_balance(balance: dict) -> str:
        return f"剩余 {balance['available']} 次，另有 {balance['reserved']} 次正在排队"

    def _result(self, result: dict, key: str, speak=False) -> dict:
        result = dict(result)
        result["balance"] = self._balance(key)
        result.setdefault("viewer_key", key)
        result["speak"] = bool(speak)
        if self.notice is not None and result.get("note"):
            self.notice(result)
        return result

    def submit_event(self, event: dict) -> dict:
        if str(event.get("type") or "") == "gift":
            key = str(event.get("viewer_key") or "")
            if not key:
                return self._result({"ok": False, "reason": "missing-identity",
                                     "note": "没有拿到稳定观众 ID，这次礼物不能换算唱歌次数"}, key)
            if str(event.get("dedup_status") or "") in ("ambiguous", "conflict"):
                return self._result({"ok": False, "reason": "ambiguous-event",
                                     "note": "这次礼物无法确认是否重复，已列入待核对，没有入账"}, key)
            balance = self.ledger.credit_gift(event, self._cost())
            return self._result({"ok": True, "kind": "gift", "balance": balance,
                                 "note": f"礼物已入账，{self._note_balance(balance)}"}, key)
        picked = song_watch.from_event(event)
        if not picked:
            return {"ok": True, "ignored": True}
        if picked.get("action") == "query":
            key = str(picked.get("viewer_key") or "")
            balance = self._balance(key)
            return self._result({"ok": True, "kind": "balance", "balance": balance,
                                 "note": f"你当前{self._note_balance(balance)}，零头 {balance['remainder']}"}, key)
        return self.submit_request(picked)

    def submit_request(self, payload: dict) -> dict:
        source = str(payload.get("source") or "douyin").strip().lower()
        text = str(payload.get("text") or "").strip()
        song = str(payload.get("song") or "").strip()
        action = str(payload.get("action") or "").strip()
        if action not in ("original", "cover"):
            verdict = song_intent.decide(text, source, song)
            action = str(verdict.get("action") or "")
            song = song or str(verdict.get("song") or "")
            if action not in ("original", "cover"):
                key = str(payload.get("viewer_key") or "")
                return self._result({"ok": False, "reason": str(verdict.get("reason") or "invalid-command"),
                                     "note": "没有识别出有效的点歌或唱歌指令"}, key)
        mode = action
        uid = str(payload.get("user_id") or payload.get("uid") or "")
        key = str(payload.get("viewer_key") or "") or viewer_key(source, uid)
        user = str(payload.get("user") or payload.get("nickname") or "观众")
        manual = bool(payload.get("manual")) or source in ("console", "ambient", "script", "replay")
        moderator_free = bool(payload.get("moderator")) and bool(self.settings.get("song.moderator_free"))
        require_gift = bool(self.settings.get("song.require_gift"))
        charge = mode == "cover" and require_gift and not manual and not moderator_free
        if charge and not key:
            return self._result({"ok": False, "reason": "missing-identity",
                                 "note": "没有拿到稳定观众 ID，这次唱歌不能扣次数"}, key)
        fallback = False
        fallback_reason = ""
        if mode == "cover":
            ready = self.queue.cover_ready()
            if not ready.get("ok"):
                fallback = True
                fallback_reason = str(ready.get("reason") or "现在不能翻唱")
                mode = "original"
                charge = False
        event_id = str(payload.get("event_id") or "")
        command_id = str(payload.get("command_id") or "")
        if not command_id:
            command_id = "cmd_" + hashlib.sha256(event_id.encode("utf-8")).hexdigest()[:24] if event_id else new_id("cmd")
        command = {
            "command_id": command_id,
            "queue_item_id": new_id("queue"),
            "viewer_key": key,
            "song": song,
            "user": user,
            "source": source,
            "mode": mode,
            "text": text,
            "manual": manual,
            "at": float(payload.get("at") or time.time()),
        }
        command["payload_hash"] = _stable_hash(command)
        if hasattr(self.queue, "admission_context"):
            context = self.queue.admission_context(
                song=song, user=user, source=source, command_id=command_id,
                viewer_key=key, manual=manual, event_id=event_id,
                song_id=str(payload.get("song_id") or ""), artist=str(payload.get("artist") or ""),
                platform=str(payload.get("platform") or "netease"))
            verdict = song_limits.evaluate(context)
            if verdict.get("duplicate"):
                return self._result({"ok": True, "duplicate": True,
                                     "note": str(verdict.get("note") or "这条指令已经受理过")}, key)
            if not verdict.get("ok"):
                reason = str(verdict.get("reason") or "admission-rejected")
                note = str(verdict.get("note") or "这次没有排上")
                if verdict.get("retry_condition"):
                    note += "；" + str(verdict["retry_condition"])
                return self._result({"ok": False, "reason": reason, "note": note}, key)
        registered = self.ledger.freeze(command, self._cost()) if charge else self.ledger.register(command)
        if registered.get("duplicate"):
            return self._result({"ok": True, "duplicate": True,
                                 "queue_item_id": registered.get("queue_item_id"),
                                 "note": "这条指令已经受理过，不重复排队"}, key)
        if not registered.get("ok"):
            reason = str(registered.get("reason") or "rejected")
            note = "唱歌次数不足，先送礼累计次数" if reason == "insufficient-credits" else "这次没有排上"
            if reason == "insufficient-credits":
                note += "；" + self._note_balance(registered.get("balance") or self._balance(key))
            return self._result({"ok": False, "reason": reason, "note": note}, key)
        priority = 600 if mode == "cover" else (300 if source != "ambient" else 0)
        result = self.queue.submit(
            song, user, source, priority, mode,
            song_id=str(payload.get("song_id") or ""), artist=str(payload.get("artist") or ""),
            command_id=command_id, queue_item_id=command["queue_item_id"],
            viewer_key=key, manual=manual, event_id=event_id,
            platform=str(payload.get("platform") or "netease"))
        if not result.get("ok"):
            reason = str(result.get("reason") or "queue-rejected")
            self.ledger.reject(command["queue_item_id"], reason)
            return self._result(result | {"note": str(result.get("note") or "这次没有排上")}, key)
        self.ledger.mark_queued(command["queue_item_id"])
        note = str(result.get("note") or "")
        if not note:
            note = f"《{song}》已排队，第 {int(result.get('position') or 1)} 位"
            if mode == "cover":
                note += "；" + self._note_balance(self._balance(key))
        if fallback:
            note += "；本次未翻唱、未消耗唱歌次数"
        return self._result(result | {"mode": mode, "fallback": fallback,
                                      "fallback_reason": fallback_reason, "note": note}, key)


def _publish_result(result: dict) -> None:
    from lib import notice_bus

    kind = str(result.get("kind") or ("failure" if not result.get("ok") else "song_result"))
    balance = result.get("balance") or {}
    if kind == "failure":
        text = notice_bus.failure_text(balance)
        if result.get("reason"):
            text += "原因：" + str(result["reason"])
    else:
        text = str(result.get("note") or "")
    notice_bus.publish(kind, text, viewer_key=str(result.get("viewer_key") or ""),
                       command_id=str(result.get("command_id") or ""),
                       queue_item_id=str(result.get("queue_item_id") or ""),
                       speak=bool(result.get("speak")))


_DEFAULT_SERVICE = None


def default_service() -> SongService:
    global _DEFAULT_SERVICE
    if _DEFAULT_SERVICE is None:
        import queue_svc
        _DEFAULT_SERVICE = SongService(queue_svc.ledger(), queue_svc, notice=_publish_result)
    return _DEFAULT_SERVICE


def submit_event(event: dict) -> dict:
    return default_service().submit_event(event)


def submit_request(payload: dict) -> dict:
    return default_service().submit_request(payload)
