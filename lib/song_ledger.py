from __future__ import annotations

import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS gift_events(
  event_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
  viewer_key TEXT NOT NULL, unit_value INTEGER NOT NULL,
  quantity INTEGER NOT NULL, total_value INTEGER NOT NULL,
  status TEXT NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accounts(
  viewer_key TEXT PRIMARY KEY, remainder INTEGER NOT NULL,
  available INTEGER NOT NULL, reserved INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS commands(
  command_id TEXT PRIMARY KEY, payload_hash TEXT NOT NULL,
  viewer_key TEXT NOT NULL, queue_item_id TEXT, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reservations(
  queue_item_id TEXT PRIMARY KEY, command_id TEXT UNIQUE NOT NULL,
  viewer_key TEXT NOT NULL, state TEXT NOT NULL,
  unit_cost INTEGER NOT NULL, created_at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS ledger_entries(
  id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL,
  ref_id TEXT NOT NULL, viewer_key TEXT NOT NULL,
  delta_available INTEGER NOT NULL, delta_reserved INTEGER NOT NULL,
  delta_remainder INTEGER NOT NULL, detail_json TEXT NOT NULL,
  created_at REAL NOT NULL, UNIQUE(kind, ref_id));
CREATE TABLE IF NOT EXISTS meta(
  key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def _hash(value) -> str:
    import hashlib
    if isinstance(value, dict):
        value = {key: item for key, item in value.items()
                 if key not in ("payload_hash", "ts", "created_at")}
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True,
                           separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class SongLedger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript(SCHEMA)

    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=5000")
            conn.execute("PRAGMA synchronous=NORMAL")
            yield conn
        finally:
            conn.close()

    @staticmethod
    def _begin(conn):
        conn.execute("BEGIN IMMEDIATE")

    @staticmethod
    def _account(conn, viewer_key):
        conn.execute("INSERT OR IGNORE INTO accounts(viewer_key,remainder,available,reserved)"
                     " VALUES(?,0,0,0)", (viewer_key,))
        return conn.execute("SELECT remainder,available,reserved FROM accounts"
                            " WHERE viewer_key=?", (viewer_key,)).fetchone()

    @staticmethod
    def _entry(conn, kind, ref_id, viewer_key, available, reserved, remainder, detail=None,
               created_at=None):
        conn.execute("INSERT OR IGNORE INTO ledger_entries"
                     "(kind,ref_id,viewer_key,delta_available,delta_reserved,delta_remainder,"
                     "detail_json,created_at) VALUES(?,?,?,?,?,?,?,?)",
                     (kind, ref_id, viewer_key, available, reserved, remainder,
                      json.dumps(detail or {}, ensure_ascii=False),
                      time.time() if created_at is None else float(created_at)))

    @staticmethod
    def _viewer_of(conn, ref_id):
        row = conn.execute("SELECT viewer_key FROM reservations WHERE queue_item_id=?", (ref_id,)).fetchone()
        return str(row["viewer_key"]) if row else ""

    def _viewer_for_item(self, queue_item_id):
        with self._connect() as conn:
            return self._viewer_of(conn, queue_item_id)

    @staticmethod
    def _migration_at(conn) -> float:
        row = conn.execute("SELECT value FROM meta WHERE key='song-ledger-migration-at'").fetchone()
        if not row:
            row = conn.execute("SELECT MIN(created_at) FROM ledger_entries"
                               " WHERE kind='migration'").fetchone()
        try:
            return float(row[0] or 0) if row else 0.0
        except (TypeError, ValueError):
            return 0.0

    def balance(self, viewer_key: str) -> dict:
        if not viewer_key:
            return {"available": 0, "reserved": 0, "remainder": 0}
        with self._connect() as conn:
            row = self._account(conn, viewer_key)
            return {"available": int(row["available"]), "reserved": int(row["reserved"]),
                    "remainder": int(row["remainder"])}

    def credit_gift(self, event: dict, cost: int) -> dict:
        cost = int(cost)
        if cost < 1:
            raise ValueError("唱歌费用必须大于 0")
        event_id = str(event.get("event_id") or "")
        viewer_key = str(event.get("viewer_key") or "")
        if not event_id or not viewer_key:
            raise ValueError("礼物入账需要 event_id 和 viewer_key")
        unit = int(event.get("unit_value") or 0)
        quantity = max(1, int(event.get("quantity") or event.get("count") or 1))
        if unit < 0:
            raise ValueError("礼物单价不能为负数")
        total = unit * quantity
        payload_hash = str(event.get("payload_hash") or _hash(event))
        try:
            event_at = float(event.get("ts") or 0)
        except (TypeError, ValueError):
            event_at = 0.0
        with self._connect() as conn:
            self._begin(conn)
            previous = conn.execute("SELECT payload_hash FROM gift_events WHERE event_id=?",
                                    (event_id,)).fetchone()
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise ValueError(f"礼物事件 ID 内容冲突：{event_id}")
                conn.rollback()
                return self.balance(viewer_key)
            if 0 < event_at < self._migration_at(conn):
                conn.execute("INSERT INTO gift_events"
                             "(event_id,payload_hash,viewer_key,unit_value,quantity,total_value,status,created_at)"
                             " VALUES(?,?,?,?,?,?,?,?)",
                             (event_id, payload_hash, viewer_key, unit, quantity, total,
                              "migrated", time.time()))
                conn.commit()
                return self.balance(viewer_key)
            account = self._account(conn, viewer_key)
            combined = int(account["remainder"]) + total
            added = combined // cost
            remainder = combined % cost
            conn.execute("INSERT INTO gift_events"
                         "(event_id,payload_hash,viewer_key,unit_value,quantity,total_value,status,created_at)"
                         " VALUES(?,?,?,?,?,?,?,?)",
                         (event_id, payload_hash, viewer_key, unit, quantity, total, "credited", time.time()))
            conn.execute("UPDATE accounts SET available=available+?,remainder=? WHERE viewer_key=?",
                         (added, remainder, viewer_key))
            self._entry(conn, "gift", event_id, viewer_key, added, 0,
                        remainder - int(account["remainder"]),
                        {"unit_value": unit, "quantity": quantity, "cost": cost})
            conn.commit()
        return self.balance(viewer_key)

    def freeze(self, command: dict, cost: int) -> dict:
        cost = int(cost)
        if cost < 1:
            raise ValueError("唱歌费用必须大于 0")
        command_id = str(command.get("command_id") or "")
        queue_item_id = str(command.get("queue_item_id") or "")
        viewer_key = str(command.get("viewer_key") or "")
        if not command_id or not queue_item_id or not viewer_key:
            return {"ok": False, "reason": "missing-identity", "balance": self.balance(viewer_key)}
        payload_hash = str(command.get("payload_hash") or _hash(command))
        with self._connect() as conn:
            self._begin(conn)
            previous = conn.execute("SELECT payload_hash,queue_item_id FROM commands WHERE command_id=?",
                                    (command_id,)).fetchone()
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise ValueError(f"指令 ID 内容冲突：{command_id}")
                conn.rollback()
                return {"ok": True, "duplicate": True, "queue_item_id": previous["queue_item_id"],
                        "balance": self.balance(viewer_key)}
            account = self._account(conn, viewer_key)
            if int(account["available"]) < 1:
                conn.rollback()
                return {"ok": False, "reason": "insufficient-credits", "balance": self.balance(viewer_key)}
            conn.execute("INSERT INTO commands(command_id,payload_hash,viewer_key,queue_item_id,status)"
                         " VALUES(?,?,?,?,?)", (command_id, payload_hash, viewer_key, queue_item_id, "freezing"))
            conn.execute("INSERT INTO reservations(queue_item_id,command_id,viewer_key,state,unit_cost,created_at)"
                         " VALUES(?,?,?,?,?,?)",
                         (queue_item_id, command_id, viewer_key, "freezing", cost, time.time()))
            conn.execute("UPDATE accounts SET available=available-1,reserved=reserved+1 WHERE viewer_key=?",
                         (viewer_key,))
            self._entry(conn, "freeze", queue_item_id, viewer_key, -1, 1, 0, {"command_id": command_id})
            conn.commit()
        return {"ok": True, "queue_item_id": queue_item_id, "balance": self.balance(viewer_key)}

    def register(self, command: dict) -> dict:
        command_id = str(command.get("command_id") or "")
        queue_item_id = str(command.get("queue_item_id") or "")
        viewer_key = str(command.get("viewer_key") or "")
        if not command_id or not queue_item_id or not viewer_key:
            return {"ok": False, "reason": "missing-identity", "balance": self.balance(viewer_key)}
        payload_hash = str(command.get("payload_hash") or _hash(command))
        with self._connect() as conn:
            self._begin(conn)
            previous = conn.execute("SELECT payload_hash,queue_item_id FROM commands WHERE command_id=?",
                                    (command_id,)).fetchone()
            if previous:
                if previous["payload_hash"] != payload_hash:
                    raise ValueError(f"指令 ID 内容冲突：{command_id}")
                conn.rollback()
                return {"ok": True, "duplicate": True, "queue_item_id": previous["queue_item_id"],
                        "balance": self.balance(viewer_key)}
            conn.execute("INSERT INTO commands(command_id,payload_hash,viewer_key,queue_item_id,status)"
                         " VALUES(?,?,?,?,?)", (command_id, payload_hash, viewer_key, queue_item_id, "accepted"))
            conn.commit()
        return {"ok": True, "queue_item_id": queue_item_id, "balance": self.balance(viewer_key)}

    def reject(self, queue_item_id: str, reason: str) -> dict:
        with self._connect() as conn:
            row = conn.execute("SELECT state FROM reservations WHERE queue_item_id=?", (queue_item_id,)).fetchone()
        if row:
            return self.release(queue_item_id, reason)
        with self._connect() as conn:
            self._begin(conn)
            conn.execute("UPDATE commands SET status='rejected' WHERE queue_item_id=?", (queue_item_id,))
            conn.commit()
        return {"ok": False, "reason": reason}

    def mark_queued(self, queue_item_id: str) -> dict:
        with self._connect() as conn:
            self._begin(conn)
            conn.execute("UPDATE reservations SET state='queued' WHERE queue_item_id=? AND state='freezing'",
                         (queue_item_id,))
            conn.execute("UPDATE commands SET status='queued' WHERE queue_item_id=?", (queue_item_id,))
            viewer_key = self._viewer_of(conn, queue_item_id)
            conn.commit()
        return self.balance(viewer_key)

    def mark_playing(self, queue_item_id: str) -> dict:
        with self._connect() as conn:
            self._begin(conn)
            conn.execute("UPDATE reservations SET state='playing' WHERE queue_item_id=? AND state IN ('freezing','queued')",
                         (queue_item_id,))
            conn.execute("UPDATE commands SET status='playing' WHERE queue_item_id=?", (queue_item_id,))
            viewer_key = self._viewer_of(conn, queue_item_id)
            conn.commit()
        return self.balance(viewer_key)

    def settle(self, queue_item_id: str) -> dict:
        viewer_key = self._viewer_for_item(queue_item_id)
        with self._connect() as conn:
            self._begin(conn)
            row = conn.execute("SELECT viewer_key,state FROM reservations WHERE queue_item_id=?",
                               (queue_item_id,)).fetchone()
            if not row or row["state"] in ("released", "settled"):
                conn.rollback()
                return self.balance(viewer_key)
            viewer_key = row["viewer_key"]
            conn.execute("UPDATE reservations SET state='settled' WHERE queue_item_id=?", (queue_item_id,))
            conn.execute("UPDATE commands SET status='completed' WHERE queue_item_id=?", (queue_item_id,))
            conn.execute("UPDATE accounts SET reserved=reserved-1 WHERE viewer_key=?", (viewer_key,))
            self._entry(conn, "settle", queue_item_id, viewer_key, 0, -1, 0)
            conn.commit()
        return self.balance(viewer_key)

    def release(self, queue_item_id: str, reason: str) -> dict:
        viewer_key = self._viewer_for_item(queue_item_id)
        with self._connect() as conn:
            self._begin(conn)
            row = conn.execute("SELECT viewer_key,state FROM reservations WHERE queue_item_id=?",
                               (queue_item_id,)).fetchone()
            if not row:
                command = conn.execute(
                    "SELECT viewer_key,status FROM commands WHERE queue_item_id=?"
                    " ORDER BY rowid LIMIT 1", (queue_item_id,)).fetchone()
                if command:
                    viewer_key = str(command["viewer_key"])
                    conn.execute(
                        "UPDATE commands SET status='released' WHERE queue_item_id=?"
                        " AND status IN ('freezing','queued','playing')", (queue_item_id,))
                    conn.commit()
                else:
                    conn.rollback()
                return self.balance(viewer_key)
            if row["state"] in ("released", "settled"):
                conn.rollback()
                return self.balance(viewer_key)
            viewer_key = row["viewer_key"]
            conn.execute("UPDATE reservations SET state='released' WHERE queue_item_id=?", (queue_item_id,))
            conn.execute("UPDATE commands SET status='released' WHERE queue_item_id=?", (queue_item_id,))
            conn.execute("UPDATE accounts SET available=available+1,reserved=reserved-1 WHERE viewer_key=?",
                         (viewer_key,))
            self._entry(conn, "release", queue_item_id, viewer_key, 1, -1, 0, {"reason": reason})
            conn.commit()
        return self.balance(viewer_key)

    def reconcile(self, active_items: list[dict]) -> dict:
        active = {str(item.get("queue_item_id") or "") for item in active_items if isinstance(item, dict)}
        active.discard("")
        released = 0
        with self._connect() as conn:
            rows = conn.execute("SELECT queue_item_id,state FROM reservations"
                                " WHERE state IN ('freezing','queued','playing')").fetchall()
        for row in rows:
            queue_item_id = row["queue_item_id"]
            if queue_item_id not in active:
                self.release(queue_item_id, "restart-missing")
                released += 1
            elif row["state"] == "freezing":
                self.mark_queued(queue_item_id)
        return {"released": released, "active": len(active)}
