from __future__ import annotations

import asyncio
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import affinity
import hub
import queue_svc
import song_service
from lib.song_ledger import SongLedger

SOURCE_AFFINITY = os.path.join(ROOT, "data", "affinity.json")
SOURCE_NOTICES = os.path.join(ROOT, "data", "notices.jsonl")


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def event(kind, event_id, uid="u1", **kwargs):
    row = {"type": kind, "source": "douyin", "user_id": uid,
           "viewer_key": f"douyin:{uid}", "event_id": event_id,
           "nickname": "测试观众", "ts": time.time()}
    return row | kwargs


def append_events(path, rows):
    with open(path, "a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


async def tail_once():
    with __import__("contextlib").suppress(TimeoutError):
        await asyncio.wait_for(hub.tail_events(None), 0.8)


def main() -> int:
    failures = []
    source_affinity_before = _sha(SOURCE_AFFINITY)
    source_notices_before = _sha(SOURCE_NOTICES)
    original = {name: getattr(hub, name) for name in ("EVENTS_FILE", "EVENTS_OFFSET_FILE")}
    original_service = song_service._DEFAULT_SERVICE
    original_ledger = queue_svc._LEDGER
    original_state = queue_svc.STATE
    original_queue = (queue_svc._queue, queue_svc._current, queue_svc._seq)
    original_env = os.environ.get("PYMSS_DATA_DIR")
    original_affinity_file = affinity.FILE
    original_affinity_lock = affinity.LOCK_FILE
    try:
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["PYMSS_DATA_DIR"] = tmp
            affinity.FILE = str(Path(tmp) / "affinity.json")
            affinity.LOCK_FILE = str(Path(tmp) / "affinity.lock")
            events = Path(tmp) / "events.jsonl"
            events.write_text("", encoding="utf-8")
            offset = Path(tmp) / "events.offset"
            offset.write_text('{"offset": 0}', encoding="utf-8")
            hub.EVENTS_FILE = str(events)
            hub.EVENTS_OFFSET_FILE = str(offset)
            hub.clients.clear()
            ledger = SongLedger(Path(tmp) / "live_state.db")
            queue_svc._LEDGER = ledger
            queue_svc.STATE = str(Path(tmp) / "queue_state.json")
            queue_svc._queue, queue_svc._current, queue_svc._seq = [], None, 0
            queue_svc._ADMISSION_RESULTS.clear()
            queue_svc._REQUEST_TIMES.clear()
            queue_svc._RETRYING.clear()
            queue_svc._prepare_failed.clear()
            queue_svc.cover_ready = lambda: {"ok": True}
            queue_svc.cover_retry_allowed = lambda _song: True
            queue_svc._kick_prepare = lambda: None
            settings = {"song.require_gift": True, "song.cost": 10, "song.moderator_free": False}
            song_service._DEFAULT_SERVICE = song_service.SongService(
                ledger, queue_svc, settings, notice=song_service._publish_result)

            append_events(events, [event("gift", "gift-20", unit_value=20, quantity=1),
                                   event("chat", "original-1", text="点歌 晴天")])
            asyncio.run(tail_once())
            balance = ledger.balance("douyin:u1")
            if balance != {"available": 2, "reserved": 0, "remainder": 0}:
                failures.append(f"20 礼物和原曲后余额错误：{balance}")

            append_events(events, [event("chat", "cover-1", text="唱 晴天"),
                                   event("chat", "cover-1", text="唱 晴天"),
                                   event("gift", "gift-25", unit_value=25, quantity=1)])
            asyncio.run(tail_once())
            balance = ledger.balance("douyin:u1")
            if balance != {"available": 3, "reserved": 1, "remainder": 5}:
                failures.append(f"25 礼物、付费唱歌和重复指令后余额错误：{balance}")
            if len(queue_svc._queue) != 2:
                failures.append(f"原曲和翻唱应各排一项，实际 {len(queue_svc._queue)}")

            cover = next(item for item in queue_svc._queue if item["mode"] == "cover")
            queue_svc.finish_business_item(cover, "failed", "cover", "prepare failed", ledger)
            if ledger.balance("douyin:u1")["available"] != 4:
                failures.append("失败唱歌没有返还一次")
            queue_svc.finish_business_item(cover, "degraded", "original", "cover unavailable", ledger)
            if ledger.balance("douyin:u1")["available"] != 4:
                failures.append("降级重复返还不应改变余额")

            append_events(events, [event("chat", "cover-2", text="唱 稻香")])
            asyncio.run(tail_once())
            second = next(item for item in queue_svc._queue if item["command_id"] != cover["command_id"]
                          and item["mode"] == "cover")
            queue_svc.finish_business_item(second, "completed", "cover", "", ledger)
            if ledger.balance("douyin:u1") != {"available": 3, "reserved": 0, "remainder": 5}:
                failures.append(f"成功唱歌应只消耗一次：{ledger.balance('douyin:u1')}")

            append_events(events, [event("chat", "cover-poor", uid="poor", text="唱 无余额"),
                                   event("chat", "query-1", text="我还剩几次唱歌")])
            asyncio.run(tail_once())
            poor = ledger.balance("douyin:poor")
            if poor["reserved"] != 0 or poor["available"] != 0:
                failures.append("余额不足不应进入付费队列")
            notices = [json.loads(line) for line in (Path(tmp) / "notices.jsonl").read_text(
                encoding="utf-8").splitlines()]
            balance_notices = [row for row in notices if row.get("kind") == "balance"]
            if not balance_notices or any(row.get("speak") for row in balance_notices):
                failures.append("查询通知不应触发 TTS")
            if any(row.get("type") != "notice" for row in notices):
                failures.append("通知缺少插件可消费的 type=notice")

            append_events(events, [event("gift", "race-gift", uid="race", unit_value=20, quantity=1)])
            append_events(events, [event("chat", f"concurrent-{index}", uid="race", text=f"唱 并发{index}")
                                   for index in range(20)])
            asyncio.run(tail_once())
            race = ledger.balance("douyin:race")
            if race != {"available": 0, "reserved": 2, "remainder": 0}:
                failures.append(f"并发两个次数不应透支：{race}")

            playing = next(item for item in queue_svc._queue
                           if item["viewer_key"] == "douyin:race" and item["state"] == "queued")
            playing["state"] = "playing"
            queue_svc.ledger().mark_playing(playing["queue_item_id"])
            active = [dict(item) for item in queue_svc._queue
                      if item["queue_item_id"] != playing["queue_item_id"]]
            queue_svc.ledger().reconcile(active)
            race = ledger.balance("douyin:race")
            if race["reserved"] != 1:
                failures.append(f"重启应只保留仍在队列的冻结：{race}")

            import hub_handlers_media
            asyncio.run(hub_handlers_media.handle_queue_clear(None))
            if ledger.balance("douyin:race")["reserved"] != 0:
                failures.append("清队列后仍有未解除冻结")
            if queue_svc._queue:
                failures.append("清队列后仍有测试任务")

            with tempfile.TemporaryDirectory() as restart_tmp:
                restart_db = SongLedger(Path(restart_tmp) / "restart.db")
                if restart_db.balance("douyin:u1")["reserved"] != 0:
                    failures.append("新库不应带入测试冻结")
    except Exception as error:  # noqa: BLE001 - 先恢复全局现场，再报告所有链路异常
        failures.append(f"隔离链路异常：{type(error).__name__}: {error}")
    finally:
        hub.EVENTS_FILE = original["EVENTS_FILE"]
        hub.EVENTS_OFFSET_FILE = original["EVENTS_OFFSET_FILE"]
        song_service._DEFAULT_SERVICE = original_service
        queue_svc._LEDGER = original_ledger
        queue_svc.STATE = original_state
        queue_svc._queue, queue_svc._current, queue_svc._seq = original_queue
        affinity.FILE = original_affinity_file
        affinity.LOCK_FILE = original_affinity_lock
        if original_env is None:
            os.environ.pop("PYMSS_DATA_DIR", None)
        else:
            os.environ["PYMSS_DATA_DIR"] = original_env

    if _sha(SOURCE_AFFINITY) != source_affinity_before:
        failures.append(f"测试写到源码 data/affinity.json：{SOURCE_AFFINITY}")
    if _sha(SOURCE_NOTICES) != source_notices_before:
        failures.append(f"测试写到源码 data/notices.jsonl：{SOURCE_NOTICES}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("隔离事件链通过：礼物 / 冻结 / 成功 / 失败 / 降级 / 并发 / 重启 / 通知")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
