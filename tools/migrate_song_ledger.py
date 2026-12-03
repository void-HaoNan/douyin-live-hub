from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lib.song_ledger import SongLedger

BACKUPS = ROOT.parent / "backups"
MIGRATION_KEY = "song-ledger-migration-v1"


def _migration_ref(viewer_key: str) -> str:
    return f"{MIGRATION_KEY}:{viewer_key}"


def migrate(legacy: dict, affinity, cost: int) -> dict:
    cost = int(cost)
    if cost < 1:
        raise ValueError("唱歌费用必须大于 0")
    if isinstance(affinity, dict):
        affinity = [dict(value, viewer_key=key) if isinstance(value, dict) else
                    {"viewer_key": key, "name": value}
                    for key, value in affinity.items()]
    names: dict[str, set[str]] = {}
    for item in affinity or []:
        if not isinstance(item, dict):
            continue
        viewer_key = str(item.get("viewer_key") or "")
        name = str(item.get("name") or "")
        if viewer_key and name:
            names.setdefault(name, set()).add(viewer_key)

    report = {"version": 1, "cost": cost, "accounts": {}, "conflicts": [], "queue": []}
    for name, raw_value in (legacy or {}).items():
        value = int(raw_value)
        if value < 0:
            raise ValueError("旧礼物余额不能为负数")
        uids = names.get(str(name), set())
        if len(uids) != 1:
            report["conflicts"].append({
                "name": name,
                "value": value,
                "reason": "no-uid" if not uids else "multiple-uids",
            })
            continue
        viewer_key = next(iter(uids))
        report["accounts"][viewer_key] = {
            "available": value // cost,
            "reserved": 0,
            "remainder": value % cost,
        }
    return report


def _migration_detail(balance: dict, cost: int, *, backfill: bool = False) -> dict:
    available = int(balance.get("available") or 0)
    remainder = int(balance.get("remainder") or 0)
    detail = {
        "source": "gift_credits",
        "migration_ref": MIGRATION_KEY,
        "baseline_available": available,
        "baseline_remainder": remainder,
    }
    if cost > 0:
        detail["cost"] = cost
        detail["baseline_points"] = available * cost + remainder
    if backfill:
        detail["backfill"] = True
    return detail


def apply_migration(report: dict, db: SongLedger, queue: list[dict]) -> None:
    accounts = report.get("accounts", {})
    cost = int(report.get("cost") or 0)
    with db._connect() as conn:
        db._begin(conn)
        applied = conn.execute("SELECT 1 FROM meta WHERE key=?", (MIGRATION_KEY,)).fetchone()
        existing = conn.execute(
            "SELECT 1 FROM ledger_entries WHERE kind='migration' LIMIT 1").fetchone()
        if applied or existing:
            conn.rollback()
            raise ValueError("历史迁移已经执行，不能重复 apply")
        for viewer_key, balance in accounts.items():
            db._account(conn, viewer_key)
            conn.execute(
                "UPDATE accounts SET available=available+?,remainder=remainder+? WHERE viewer_key=?",
                (int(balance["available"]), int(balance["remainder"]), viewer_key),
            )
            db._entry(conn, "migration", _migration_ref(viewer_key), viewer_key,
                      int(balance["available"]), 0, int(balance["remainder"]),
                      _migration_detail(balance, cost))
        conn.execute("INSERT INTO meta(key,value) VALUES(?,?)", (MIGRATION_KEY, "applied"))
        conn.execute("INSERT INTO meta(key,value) VALUES('song-ledger-migration-at',?)",
                     (str(time.time()),))
        conn.commit()
    for item in queue:
        if isinstance(item, dict):
            item["legacy_unsettled"] = True


def backfill_migration_entries(db: SongLedger, report: dict, *, dry_run: bool = True,
                               migration_at: float | None = None) -> dict:
    """补登记已执行迁移的逐账户审计行；只写 ledger_entries，不改 accounts。"""
    accounts = report.get("accounts", {})
    cost = int(report.get("cost") or 0)
    with db._connect() as conn:
        applied = conn.execute("SELECT 1 FROM meta WHERE key=?", (MIGRATION_KEY,)).fetchone()
        if not applied:
            raise ValueError("账本未执行历史迁移，不能补登记")
        if migration_at is None:
            row = conn.execute("SELECT value FROM meta WHERE key='song-ledger-migration-at'").fetchone()
            if not row:
                raise ValueError("缺少迁移截止时间，不能补登记")
            migration_at = float(row[0])
        existing: dict[str, list[str]] = {}
        for row in conn.execute("SELECT viewer_key,ref_id FROM ledger_entries WHERE kind='migration'"):
            existing.setdefault(str(row["viewer_key"]), []).append(str(row["ref_id"]))
        present = {str(row[0]) for row in conn.execute("SELECT viewer_key FROM accounts")}
        planned = []
        missing = 0
        for viewer_key, balance in accounts.items():
            if viewer_key in existing:
                continue
            if viewer_key not in present:
                missing += 1
                continue
            planned.append((viewer_key, balance))
        already_global = sum(
            1 for viewer_key in accounts
            if MIGRATION_KEY in existing.get(viewer_key, [])
        )
        result = {
            "dry_run": bool(dry_run),
            "accounts": len(accounts),
            "already": sum(1 for viewer_key in accounts if viewer_key in existing),
            "already_global": already_global,
            "planned": len(planned),
            "inserted": 0,
            "missing_accounts": missing,
        }
        if dry_run or not planned:
            return result
        db._begin(conn)
        inserted = 0
        for viewer_key, balance in planned:
            if viewer_key in existing:
                continue
            changes = conn.total_changes
            db._entry(conn, "migration", _migration_ref(viewer_key), viewer_key,
                      int(balance["available"]), 0, int(balance["remainder"]),
                      _migration_detail(balance, cost, backfill=True),
                      created_at=migration_at)
            if conn.total_changes > changes:
                inserted += 1
        conn.commit()
        result["inserted"] = inserted
        return result


def _read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8"))


def _source_path(source: str) -> Path:
    if source != "latest":
        return Path(source).expanduser().resolve()
    backups = BACKUPS
    candidates = [path.parent for path in backups.glob("*/manifest.json")
                  if (path.parent / "runtime" / "data").is_dir()]
    if not candidates:
        raise ValueError("backups 下没有含 manifest 的可用备份")
    return max(candidates, key=lambda path: (path.stat().st_mtime, path.name))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="迁移旧礼物点歌余额")
    parser.add_argument("--source", required=True, help="备份目录，或 latest")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--cost", type=int, default=10)
    parser.add_argument("--db", type=Path, default=ROOT / "data" / "song_ledger.db")
    parser.add_argument("--queue", type=Path, default=ROOT / "data" / "queue_state.json")
    parser.add_argument("--backfill-audit", action="store_true",
                        help="只补迁移审计流水，不改余额；dry-run 请指向账本副本")
    args = parser.parse_args(argv)

    try:
        source = _source_path(args.source)
        data = source / "runtime" / "data"
        legacy = _read_json(data / "gift_credits.json", {})
        affinity = _read_json(data / "affinity.json", {})
        report = migrate(legacy, affinity, args.cost)
        queue_data = _read_json(data / "queue_state.json", {})
        queue = queue_data.get("queue", []) if isinstance(queue_data, dict) else queue_data
        report["queue"] = queue
        if args.backfill_audit:
            if not args.db.exists():
                raise ValueError("账本不存在，无法补登记")
            db = SongLedger(args.db)
            result = backfill_migration_entries(db, report, dry_run=bool(args.dry_run))
            print(json.dumps({"source": str(source), "accounts": len(report["accounts"]),
                              "conflicts": len(report["conflicts"]),
                              "backfill": result}, ensure_ascii=False))
            return 0
        print(json.dumps({"source": str(source), "accounts": len(report["accounts"]),
                          "conflicts": len(report["conflicts"]), "queue": len(queue),
                          "applied": bool(args.apply)}, ensure_ascii=False))
        if args.apply:
            db = SongLedger(args.db)
            target_queue = _read_json(args.queue, {})
            if isinstance(target_queue, dict):
                target_items = target_queue.get("queue", [])
            else:
                target_items = target_queue
            apply_migration(report, db, target_items)
            args.queue.parent.mkdir(parents=True, exist_ok=True)
            args.queue.write_text(json.dumps(target_queue, ensure_ascii=False, indent=2), encoding="utf-8")
        return 0
    except (OSError, ValueError, TypeError, json.JSONDecodeError) as error:
        print(f"迁移失败：{type(error).__name__}: {error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
