from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    failures = []
    try:
        from lib.song_ledger import SongLedger
        from tools import migrate_song_ledger as migration_tool
        from tools.migrate_song_ledger import apply_migration, migrate
        from tools.migrate_song_ledger import main as migrate_main
    except ImportError as error:
        print(f"FAIL 迁移工具尚不可导入：{type(error).__name__}: {error}")
        return 1

    conflict = migrate({"old-name": 25},
                       affinity=[{"viewer_key": "douyin:u1", "name": "old-name"},
                                 {"viewer_key": "douyin:u2", "name": "old-name"}], cost=10)
    if conflict["accounts"] or len(conflict["conflicts"]) != 1:
        failures.append(f"同昵称不同 UID 不得合并：{conflict}")
    anonymous = migrate({"nobody": 10}, affinity=[], cost=10)
    if anonymous["accounts"] or anonymous["conflicts"][0]["reason"] != "no-uid":
        failures.append(f"无 UID 必须进入待核对：{anonymous}")
    report = migrate({"old-name": 25}, affinity=[{"viewer_key": "douyin:u1", "name": "old-name"}], cost=10)
    if report["accounts"] != {"douyin:u1": {"available": 2, "reserved": 0, "remainder": 5}}:
        failures.append(f"25 应迁移为 2 次＋余 5：{report}")

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "migration.db")
        queue = [{"id": 7, "song": "旧歌", "mode": "cover"}]
        apply_migration(report, db, queue)
        if db.balance("douyin:u1") != {"available": 2, "reserved": 0, "remainder": 5}:
            failures.append("迁移后账户不正确")
        if db.balance("legacy")["reserved"] != 0:
            failures.append("旧队列不得新增冻结")
        with db._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key='song-ledger-migration-at'").fetchone()
        if not row or float(row[0]) <= 0:
            failures.append("迁移必须记录防历史礼物重放的截止时间")
        try:
            apply_migration(report, db, queue)
        except ValueError:
            pass
        else:
            failures.append("重复 apply 必须拒绝")

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "multi-migration.db")
        multi = {
            "version": 1,
            "cost": 10,
            "accounts": {
                "douyin:u1": {"available": 2, "reserved": 0, "remainder": 5},
                "douyin:u2": {"available": 1, "reserved": 0, "remainder": 0},
                "douyin:u3": {"available": 0, "reserved": 0, "remainder": 7},
            },
            "conflicts": [],
            "queue": [],
        }
        apply_migration(multi, db, [])
        balances = {key: db.balance(key) for key in multi["accounts"]}
        if balances != multi["accounts"]:
            failures.append(f"多账户迁移余额不正确：{balances}")
        with db._connect() as conn:
            rows = conn.execute(
                "SELECT ref_id,viewer_key FROM ledger_entries WHERE kind='migration'"
                " ORDER BY viewer_key").fetchall()
        if len(rows) != len(multi["accounts"]):
            failures.append(f"每个迁移账户都应有流水，实际 {len(rows)} 条：{[tuple(row) for row in rows]}")
        refs = [row["ref_id"] for row in rows]
        if len(set(refs)) != len(refs) or any(not ref.startswith(migration_tool.MIGRATION_KEY + ":")
                                              for ref in refs):
            failures.append(f"迁移流水 ref_id 必须按账户唯一：{refs}")
        try:
            apply_migration(multi, db, [])
        except ValueError:
            pass
        else:
            failures.append("多账户重复 apply 必须拒绝")
        with db._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM ledger_entries WHERE kind='migration'").fetchone()[0]
        if count != len(multi["accounts"]):
            failures.append(f"重复 apply 不得追加迁移流水，实际 {count} 条")

    with tempfile.TemporaryDirectory() as tmp:
        db = SongLedger(Path(tmp) / "backfill.db")
        backfill = {
            "version": 1,
            "cost": 10,
            "accounts": {
                "douyin:legacy": {"available": 2, "reserved": 0, "remainder": 5},
                "douyin:new": {"available": 1, "reserved": 0, "remainder": 0},
            },
            "conflicts": [],
            "queue": [],
        }
        with db._connect() as conn:
            db._begin(conn)
            for key, balance in backfill["accounts"].items():
                db._account(conn, key)
                conn.execute(
                    "UPDATE accounts SET available=?,reserved=?,remainder=? WHERE viewer_key=?",
                    (balance["available"], balance["reserved"], balance["remainder"], key))
            db._entry(conn, "migration", migration_tool.MIGRATION_KEY, "douyin:legacy", 2, 0, 5)
            conn.execute("INSERT INTO meta(key,value) VALUES(?,'applied')",
                         (migration_tool.MIGRATION_KEY,))
            conn.execute("INSERT INTO meta(key,value) VALUES('song-ledger-migration-at','1000')")
            conn.commit()
        try:
            apply_migration(backfill, db, [])
        except ValueError:
            pass
        else:
            failures.append("已有 migration 流水时 apply 必须拒绝，不得二次增加余额")
        before = {key: db.balance(key) for key in backfill["accounts"]}

        if not hasattr(migration_tool, "backfill_migration_entries"):
            failures.append("缺少迁移审计补登记函数 backfill_migration_entries")
        else:
            plan = migration_tool.backfill_migration_entries(db, backfill, dry_run=True)
            if plan.get("planned") != 1 or plan.get("already") != 1:
                failures.append(f"dry-run 应只计划缺失账户：{plan}")
            if plan.get("already_global") != 1:
                failures.append(f"dry-run 应识别已有全局 migration 行：{plan}")
            if {key: db.balance(key) for key in backfill["accounts"]} != before:
                failures.append("dry-run 不得改变余额")
            with db._connect() as conn:
                count = conn.execute(
                    "SELECT COUNT(*) FROM ledger_entries WHERE kind='migration'").fetchone()[0]
            if count != 1:
                failures.append(f"dry-run 不得写入流水，实际 {count} 条")

            applied = migration_tool.backfill_migration_entries(db, backfill, dry_run=False)
            if applied.get("inserted") != 1:
                failures.append(f"补登记应只插入缺失账户：{applied}")
            if {key: db.balance(key) for key in backfill["accounts"]} != before:
                failures.append("补登记不得改变余额")
            again = migration_tool.backfill_migration_entries(db, backfill, dry_run=False)
            if again.get("inserted") != 0:
                failures.append(f"重复补登记必须幂等：{again}")

            with db._connect() as conn:
                rows = conn.execute(
                    "SELECT viewer_key,ref_id,detail_json,created_at FROM ledger_entries"
                    " WHERE kind='migration' ORDER BY viewer_key").fetchall()
                count = len(rows)
            if count != 2:
                failures.append(f"补登记后应保留两个账户各一条迁移流水，实际 {count} 条")
            legacy_rows = [row for row in rows if row["viewer_key"] == "douyin:legacy"]
            new_rows = [row for row in rows if row["viewer_key"] == "douyin:new"]
            if len(legacy_rows) != 1 or legacy_rows[0]["ref_id"] != migration_tool.MIGRATION_KEY:
                failures.append(f"已有全局 migration 行不得重复：{[tuple(row) for row in legacy_rows]}")
            if len(new_rows) != 1 or not new_rows[0]["ref_id"].startswith(
                    migration_tool.MIGRATION_KEY + ":"):
                failures.append(f"缺失账户应补唯一 ref_id：{[tuple(row) for row in new_rows]}")
            if new_rows:
                detail = json.loads(new_rows[0]["detail_json"])
                if detail.get("baseline_available") != 1 or detail.get("baseline_remainder") != 0:
                    failures.append(f"补登记必须保留原始迁移基准：{detail}")
                if detail.get("baseline_points") != 10:
                    failures.append(f"补登记应记录原始点数：{detail}")
                if abs(float(new_rows[0]["created_at"]) - 1000.0) > 0.001:
                    failures.append(f"补登记应使用原始迁移时间：{new_rows[0]['created_at']}")
            with db._connect() as conn:
                total_entries = conn.execute("SELECT COUNT(*) FROM ledger_entries").fetchone()[0]
            if total_entries != 2:
                failures.append(f"补登记不得新增余额变动流水，实际 {total_entries} 条")

    with tempfile.TemporaryDirectory() as tmp:
        backup = Path(tmp) / "refactor-test"
        data = backup / "runtime" / "data"
        data.mkdir(parents=True)
        (backup / "manifest.json").write_text("{}", encoding="utf-8")
        (data / "gift_credits.json").write_text(json.dumps({"old-name": 25}), encoding="utf-8")
        (data / "affinity.json").write_text(json.dumps({"douyin:u1": {"name": "old-name"}}), encoding="utf-8")
        (data / "queue_state.json").write_text("{}", encoding="utf-8")
        result = migrate_main(["--source", str(backup), "--dry-run"])
        if result != 0:
            failures.append("临时备份 dry-run 应成功")
        migration_tool.BACKUPS = Path(tmp)
        latest = migrate_main(["--source", "latest", "--dry-run"])
        if latest != 0:
            failures.append("latest 应解析项目级 backups 中的最新有效备份")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("迁移测试通过：唯一 UID / 冲突 / 旧队列 / dry-run / 防重复")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
