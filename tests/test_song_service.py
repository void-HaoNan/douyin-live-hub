from __future__ import annotations

import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


class FakeQueue:
    def __init__(self, ready=True, accept=True):
        self.ready = ready
        self.accept = accept
        self.calls = []
        self.context = None

    def admission_context(self, **_kwargs):
        return self.context or {"guarded": True, "queue_len": 0, "request_rate": 0}

    def cover_ready(self):
        return {"ok": self.ready, "reason": "测试翻唱不可用"}

    def submit(self, song, user, source, priority, mode="cover", **kwargs):
        self.calls.append({"song": song, "user": user, "source": source,
                           "priority": priority, "mode": mode, **kwargs})
        if not self.accept:
            return {"ok": False, "reason": "queue-full", "note": "测试队列已满"}
        return {"ok": True, "id": len(self.calls), "position": len(self.calls),
                "song": song, "mode": mode, "queue_item_id": kwargs.get("queue_item_id")}


def event(text, event_id="event-1", uid="u1", source="douyin"):
    return {"type": "chat", "source": source, "user_id": uid,
            "viewer_key": f"{source}:{uid}" if uid else "", "nickname": "测试观众",
            "event_id": event_id, "text": text, "ts": time.time()}


def main() -> int:
    failures = []
    try:
        from lib.song_ledger import SongLedger
        from song_service import SongService
    except ImportError as error:
        print(f"FAIL 业务服务尚不可导入：{type(error).__name__}: {error}")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        ledger = SongLedger(root / "service.db")
        settings = {"song.require_gift": True, "song.cost": 10, "song.moderator_free": False}
        queue = FakeQueue()
        service = SongService(ledger, queue, settings)
        original = service.submit_event(event("点歌 晴天", "original-1"))
        if not original.get("ok") or queue.calls[-1]["mode"] != "original":
            failures.append(f"点歌必须放原曲：{original}")
        if ledger.balance("douyin:u1")["reserved"] != 0:
            failures.append("点歌不得冻结唱歌次数")

        ledger.credit_gift({"event_id": "gift-20", "viewer_key": "douyin:u1",
                            "unit_value": 20, "quantity": 1}, 10)
        queued = service.submit_event(event("唱 晴天", "cover-1"))
        if not queued.get("ok") or queue.calls[-1]["mode"] != "cover":
            failures.append(f"唱歌应进入翻唱队列：{queued}")
        balance = ledger.balance("douyin:u1")
        if balance != {"available": 1, "reserved": 1, "remainder": 0}:
            failures.append(f"付费唱歌应冻结一次：{balance}")
        if not queue.calls[-1].get("command_id") or not queue.calls[-1].get("queue_item_id"):
            failures.append("队列任务缺少指令或任务身份")

        repeated = service.submit_event(event("唱 晴天", "cover-1"))
        if not repeated.get("duplicate") or len(queue.calls) != 2:
            failures.append("同一唱歌事件不得重复入队")
        via_http = service.submit_request(event("唱 晴天", "cover-1"))
        if not via_http.get("duplicate") or len(queue.calls) != 2:
            failures.append("HTTP 与事件入口必须共享指令幂等")

        rejected_service = SongService(ledger, FakeQueue(accept=False), settings)
        rejected = rejected_service.submit_event(event("唱 稻香", "cover-reject"))
        if rejected.get("ok") or ledger.balance("douyin:u1")["reserved"] != 1:
            failures.append(f"队列拒绝必须立即解除冻结：{rejected}")

        full_queue = FakeQueue()
        full_queue.context = {"guarded": True, "queue_len": 12, "request_rate": 0}
        full_service = SongService(ledger, full_queue, settings)
        full = full_service.submit_event(event("唱 花海", "cover-full"))
        if full.get("ok") or full.get("reason") != "queue-full" or full_queue.calls:
            failures.append(f"队列满必须在提交前拒绝：{full}")
        if ledger.balance("douyin:u1")["reserved"] != 1:
            failures.append("预检拒绝不得改变冻结数")

        poor_service = SongService(SongLedger(root / "poor.db"), FakeQueue(), settings)
        insufficient = poor_service.submit_event(event("唱 七里香", "cover-insufficient"))
        if insufficient.get("ok") or insufficient.get("reason") != "insufficient-credits":
            failures.append(f"余额不足应明确拒绝：{insufficient}")

        free_service = SongService(ledger, FakeQueue(), settings | {"song.require_gift": False})
        free = free_service.submit_event(event("唱 简单爱", "cover-free"))
        if not free.get("ok") or ledger.balance("douyin:u1")["reserved"] != 1:
            failures.append(f"关闭唱歌礼物后不得新增冻结：{free}")

        fallback_service = SongService(ledger, FakeQueue(ready=False), settings)
        fallback = fallback_service.submit_event(event("唱 安静", "cover-fallback"))
        if not fallback.get("fallback") or fallback.get("mode") != "original":
            failures.append(f"翻唱不可用应降级原曲：{fallback}")
        if ledger.balance("douyin:u1")["reserved"] != 1:
            failures.append("降级原曲不得冻结次数")

        gift_service = SongService(ledger, FakeQueue(), settings)
        credited = gift_service.submit_event({"type": "gift", "source": "douyin",
                                              "viewer_key": "douyin:u1", "user_id": "u1",
                                              "event_id": "gift-25", "gift": "花",
                                              "unit_value": 25, "quantity": 1})
        if credited.get("balance") != {"available": 3, "reserved": 1, "remainder": 5}:
            failures.append(f"25 应换算为可用 3、冻结 1、零头 5：{credited}")
        gift_service.submit_event({"type": "gift", "source": "douyin",
                                   "viewer_key": "douyin:u1", "user_id": "u1",
                                   "event_id": "gift-25", "gift": "花",
                                   "unit_value": 25, "quantity": 1})
        if ledger.balance("douyin:u1")["available"] != 3:
            failures.append("重复礼物不得重复换算次数")

        query = gift_service.submit_event(event("我还剩几次唱歌", "query-1"))
        if not query.get("ok") or query.get("speak") is not False or "3" not in query.get("note", ""):
            failures.append(f"次数查询应只出文字且包含余额：{query}")
        if query.get("balance", {}).get("reserved") != 1:
            failures.append(f"查询应包含冻结次数：{query}")

        anonymous = gift_service.submit_event(event("唱 匿名歌", "anonymous-1", uid=""))
        if anonymous.get("ok") or anonymous.get("reason") != "missing-identity":
            failures.append(f"缺 UID 的付费唱歌不得建账：{anonymous}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("业务服务测试通过：原曲 / 唱歌 / 降级 / 幂等 / 查询 / 失败返还")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
