from __future__ import annotations

import os
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def gift(event_id, viewer="douyin:u1", unit=1, quantity=1):
    return {"event_id": event_id, "viewer_key": viewer,
            "unit_value": unit, "quantity": quantity}


def command(command_id, queue_id, viewer="douyin:u1"):
    return {"command_id": command_id, "queue_item_id": queue_id,
            "viewer_key": viewer, "mode": "cover"}


def main() -> int:
    failures = []
    try:
        from lib.song_ledger import SongLedger
    except ImportError as error:
        print(f"FAIL 账本模块尚不可导入：{type(error).__name__}: {error}")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "ledger.db")
        expectations = [(9, 0, 9), (10, 1, 0), (20, 2, 0), (25, 2, 5)]
        for index, (value, available, remainder) in enumerate(expectations):
            viewer = f"douyin:u{index}"
            result = db.credit_gift(gift(f"value-{value}", viewer, value), 10)
            expected = {"available": available, "reserved": 0, "remainder": remainder}
            if result != expected:
                failures.append(f"{value} 应换算为 {expected}，实际 {result}")

        db = SongLedger(Path(tmp) / "single.db")
        event = gift("gift-25", unit=25)
        if db.credit_gift(event, 10) != {"available": 2, "reserved": 0, "remainder": 5}:
            failures.append("25 的首次换算错误")
        if db.credit_gift(event, 10) != {"available": 2, "reserved": 0, "remainder": 5}:
            failures.append("重复礼物事件不得重复入账")
        try:
            db.credit_gift(gift("gift-25", unit=26), 10)
        except ValueError:
            pass
        else:
            failures.append("同一事件 ID 内容冲突必须报错")

        free = command("free-1", "free-queue-1")
        registered = db.register(free)
        if not registered.get("ok") or db.balance("douyin:u1")["reserved"] != 0:
            failures.append(f"免费指令不得冻结：{registered}")
        repeated = db.register(free)
        if not repeated.get("duplicate") or repeated.get("queue_item_id") != "free-queue-1":
            failures.append("免费重复指令必须返回原任务")
        db.reject("free-queue-1", "queue-full")
        db.reject("free-queue-1", "queue-full")
        if db.balance("douyin:u1")["reserved"] != 0:
            failures.append("免费指令拒绝不得改变冻结数")

        first = command("cmd-1", "queue-1")
        frozen = db.freeze(first, 10)
        if not frozen.get("ok") or db.balance("douyin:u1")["reserved"] != 1:
            failures.append(f"排队应冻结一次：{frozen}")
        duplicate = db.freeze(first, 10)
        if not duplicate.get("duplicate") or db.balance("douyin:u1")["reserved"] != 1:
            failures.append("重复指令不得重复冻结")
        db.release("queue-1", "prepare_failed")
        db.release("queue-1", "prepare_failed")
        if db.balance("douyin:u1") != {"available": 2, "reserved": 0, "remainder": 5}:
            failures.append("失败返还不准确或重复返还")
        second = command("cmd-2", "queue-2")
        db.freeze(second, 10)
        db.mark_queued("queue-2")
        db.settle("queue-2")
        db.settle("queue-2")
        if db.balance("douyin:u1") != {"available": 1, "reserved": 0, "remainder": 5}:
            failures.append("成功只能结算一次")
        db.freeze(command("cmd-3", "queue-3"), 10)
        db.settle("queue-3")
        insufficient = db.freeze(command("cmd-4", "queue-4"), 10)
        if insufficient.get("ok") or db.balance("douyin:u1")["reserved"] != 0:
            failures.append("余额不足不应冻结")
        try:
            db.credit_gift(gift("bad-cost", viewer="douyin:cost"), 0)
        except ValueError:
            pass
        else:
            failures.append("费用为 0 必须拒绝")

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "command-status.db")
        db.credit_gift(gift("status-gift", unit=10), 10)
        for index, playing in enumerate((False, True)):
            command_id = f"free-status-{index}"
            queue_id = f"free-status-queue-{index}"
            db.register(command(command_id, queue_id))
            db.mark_queued(queue_id)
            if playing:
                db.mark_playing(queue_id)
            before = db.balance("douyin:u1")
            returned = db.release(queue_id, "completed")
            after = db.balance("douyin:u1")
            if returned != before or after != before:
                failures.append(f"无预约释放不得改变余额：{returned}/{before}/{after}")
            with db._connect() as conn:
                status = conn.execute(
                    "SELECT status FROM commands WHERE command_id=?", (command_id,)).fetchone()[0]
                release_rows = conn.execute(
                    "SELECT COUNT(*) FROM ledger_entries WHERE kind='release'").fetchone()[0]
            if status != "released":
                failures.append(f"无预约释放应结束指令状态，实际 {status}")
            if release_rows != 0:
                failures.append(f"无预约释放不得写返还流水，实际 {release_rows} 条")
            again = db.release(queue_id, "completed")
            if again != after:
                failures.append(f"无预约释放重复调用必须幂等：{again}/{after}")
        with db._connect() as conn:
            statuses = [row[0] for row in conn.execute(
                "SELECT status FROM commands ORDER BY command_id").fetchall()]
            reservations = conn.execute("SELECT COUNT(*) FROM reservations").fetchone()[0]
        if statuses != ["released", "released"]:
            failures.append(f"无预约指令应全部进入终态：{statuses}")
        if reservations != 0:
            failures.append(f"无预约指令不得补建预约：{reservations}")

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "migration-replay.db")
        with db._connect() as conn:
            db._begin(conn)
            db._entry(conn, "migration", "song-ledger-migration-v1", "douyin:u1", 3, 0, 6)
            conn.execute("UPDATE ledger_entries SET created_at=1000 WHERE kind='migration'")
            conn.commit()
        historical = gift("historical-gift", unit=10) | {"ts": 999}
        if db.credit_gift(historical, 10)["available"] != 0:
            failures.append("迁移前的历史礼物重放不得再次增加次数")
        with db._connect() as conn:
            status = conn.execute("SELECT status FROM gift_events WHERE event_id='historical-gift'").fetchone()[0]
        if status != "migrated":
            failures.append(f"历史礼物应只登记为 migrated，实际 {status}")
        current = gift("current-gift", unit=10) | {"ts": 1001}
        if db.credit_gift(current, 10)["available"] != 1:
            failures.append("迁移后的新礼物必须正常入账")

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "concurrent.db")
        db.credit_gift(gift("concurrent-gift", unit=20), 10)
        def freeze_one(index):
            return db.freeze(command(f"concurrent-{index}", f"queue-{index}"), 10).get("ok")
        with ThreadPoolExecutor(max_workers=20) as pool:
            results = list(pool.map(freeze_one, range(20)))
        if sum(bool(item) for item in results) != 2:
            failures.append(f"两个次数只能两个冻结成功：{results}")
        if db.balance("douyin:u1") != {"available": 0, "reserved": 2, "remainder": 0}:
            failures.append(f"并发后账户不应透支：{db.balance('douyin:u1')}")

        db = SongLedger(Path(tmp) / "restart.db")
        db.credit_gift(gift("restart-gift", unit=30), 10)
        db.freeze(command("restart-queued", "restart-queued"), 10)
        db.mark_queued("restart-queued")
        db.freeze(command("restart-playing", "restart-playing"), 10)
        db.freeze(command("restart-missing", "restart-missing"), 10)
        report = db.reconcile([{"queue_item_id": "restart-queued"}])
        if report.get("released") != 2:
            failures.append(f"重启应释放中断和丢失任务：{report}")
        balance = db.balance("douyin:u1")
        if balance["reserved"] != 1:
            failures.append(f"仍在队列的任务应继续冻结：{balance}")
        db.reconcile([{"queue_item_id": "restart-queued"}])
        if db.balance("douyin:u1")["reserved"] != 1:
            failures.append("重复对账不得重复返还")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("账本测试通过：换算 / 幂等 / 并发 / 结算 / 重启对账")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
