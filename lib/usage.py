"""用量记账：明细入库 + 日汇总 + 价目表。只认数据，不管展示。

一个采集源 = 一个"往 record() 里塞行"的函数，新增来源（直连/TTS/视觉）不改这里：
    from lib import usage
    usage.record(source="astrbot", source_id=row_id, channel="live",
                 model="deepseek-flash", tok_in=1374, tok_cached=4224, tok_out=10, ts=start_time)
(source, source_id) 唯一，重复上报不会重复计账。

存储：data/usage.db
    usage_records  明细（一行一次调用）
    usage_daily    日汇总（按 天 × 来源 × 模型）
价目表：data/prices.json（可热更新；单价元/百万 token，工作日晚高峰按 peak，其余按 off）
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(HERE, "data")
DB_PATH = os.path.join(DATA_DIR, "usage.db")
PRICE_PATH = os.path.join(DATA_DIR, "prices.json")

_LOCK = threading.Lock()
_PRICE_CACHE = {"mtime": None, "data": None}
_INIT = {"done": False}

# 价目表和旧实现（lib/billing.py）保持一致：没写进 models 的模型按 default 算。
DEFAULT_PRICES = {
    "_note": "单价 = 元/百万 token。peak = 工作日 9-12、14-18；off = 其余时段（含周末）。"
             "本机这个 key 的 /v1/models 只有 deepseek-flash 和 deepseek-v4-pro，"
             "没登记的模型按 default（同 flash 价）算。改了价格想让历史账跟着重算，"
             "跑 python -m lib.usage --recalc。",
    "models": {
        "deepseek-flash": {
            "off": {"cached": 0.02, "input": 1.0, "output": 4.0},
            "peak": {"cached": 0.04, "input": 2.0, "output": 8.0},
        },
        "deepseek-v4-pro": {
            "off": {"cached": 0.15, "input": 4.5, "output": 13.5},
            "peak": {"cached": 0.30, "input": 9.0, "output": 27.0},
        },
    },
    "default": {
        "off": {"cached": 0.02, "input": 1.0, "output": 4.0},
        "peak": {"cached": 0.04, "input": 2.0, "output": 8.0},
    },
}


def is_peak(ts: float) -> bool:
    """北京时间工作日 9-12、14-18 为高峰；其余时段（含周末）按 off 价。"""
    lt = time.localtime(ts)
    if lt.tm_wday >= 5:
        return False
    return (9 <= lt.tm_hour < 12) or (14 <= lt.tm_hour < 18)


def prices() -> dict:
    """价目表：文件有就用文件，没有就按 DEFAULT_PRICES；文件改了自动重读。"""
    try:
        mtime = os.path.getmtime(PRICE_PATH)
    except OSError:
        return DEFAULT_PRICES
    if _PRICE_CACHE["mtime"] != mtime:
        try:
            with open(PRICE_PATH, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            _PRICE_CACHE["data"] = data if isinstance(data, dict) else DEFAULT_PRICES
            _PRICE_CACHE["mtime"] = mtime
        except Exception:  # noqa: BLE001 - 价目表坏了就用默认，别让记账停摆
            return DEFAULT_PRICES
    return _PRICE_CACHE["data"] or DEFAULT_PRICES


def ensure_price_file() -> str:
    """第一次启动把默认价目表落盘，方便用户照着改。已存在就不动。"""
    if os.path.isfile(PRICE_PATH):
        return PRICE_PATH
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(PRICE_PATH, "w", encoding="utf-8") as handle:
        json.dump(DEFAULT_PRICES, handle, ensure_ascii=False, indent=2)
    return PRICE_PATH


def cost_of(ts: float, model: str, tok_in: int, tok_cached: int, tok_out: int) -> float:
    """一次调用的钱：输入未命中/命中分别计价，输出单独计价。"""
    table = prices()
    entry = (table.get("models") or {}).get(str(model or "").lower())
    if not isinstance(entry, dict):
        entry = table.get("default") or DEFAULT_PRICES["default"]
    band = entry.get("peak" if is_peak(ts) else "off") or entry.get("off") or {}
    cached = float(band.get("cached") or 0.0)
    miss = float(band.get("input") or 0.0)
    out = float(band.get("output") or 0.0)
    return (int(tok_in or 0) / 1e6 * miss
            + int(tok_cached or 0) / 1e6 * cached
            + int(tok_out or 0) / 1e6 * out)


def day_of(ts: float) -> str:
    """本地日期，用作日汇总的键（跨零点是新的一天）。"""
    return time.strftime("%Y-%m-%d", time.localtime(float(ts)))


def channel_of(umo: str) -> str:
    """按会话号判用途：直播 / QQ / 其它。和旧账本 day_split 的口径一致。"""
    text = str(umo or "")
    if "!直播间" in text:
        return "live"
    if ":GroupMessage:" in text or ":FriendMessage:" in text:
        return "qq"
    return "other"


def _connect() -> sqlite3.Connection:
    os.makedirs(DATA_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=10)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    return conn


def init_db() -> None:
    if _INIT["done"]:
        return
    conn = _connect()
    try:
        conn.executescript(
            "CREATE TABLE IF NOT EXISTS usage_records ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " source TEXT NOT NULL, source_id TEXT NOT NULL, channel TEXT NOT NULL,"
            " model TEXT NOT NULL, tok_in INTEGER NOT NULL DEFAULT 0,"
            " tok_cached INTEGER NOT NULL DEFAULT 0, tok_out INTEGER NOT NULL DEFAULT 0,"
            " cost REAL NOT NULL DEFAULT 0, ts REAL NOT NULL,"
            " meta TEXT, UNIQUE(source, source_id));"
            "CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_records(ts);"
            "CREATE TABLE IF NOT EXISTS usage_daily ("
            " day TEXT NOT NULL, source TEXT NOT NULL, model TEXT NOT NULL,"
            " tok_in INTEGER NOT NULL DEFAULT 0, tok_cached INTEGER NOT NULL DEFAULT 0,"
            " tok_out INTEGER NOT NULL DEFAULT 0, cost REAL NOT NULL DEFAULT 0,"
            " PRIMARY KEY(day, source, model));"
            # 余额快照：官方接口只给当前余额，不给流水，所以靠相邻两次的差值反推
            # 「消费（下降）」和「充值/赠金（上升）」，两者分开记，上升不冲抵消费。
            "CREATE TABLE IF NOT EXISTS usage_balance ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT, ts REAL NOT NULL,"
            " currency TEXT NOT NULL DEFAULT 'CNY', total REAL NOT NULL,"
            " granted REAL NOT NULL DEFAULT 0, topped_up REAL NOT NULL DEFAULT 0,"
            " delta REAL NOT NULL DEFAULT 0, kind TEXT NOT NULL DEFAULT 'same');"
        )
        conn.commit()
        _INIT["done"] = True
    finally:
        conn.close()


def record_many(rows: list) -> int:
    """批量记账：一个连接写一批，返回真的新增了几条。

    每行是 dict：source / source_id / channel / model / tok_in / tok_cached / tok_out / ts / meta。
    逐行开连接太慢（实测 74 行/秒，一万多行要两分钟），采集器一律用这个。
    """
    if not rows:
        return 0
    prepared = []
    for item in rows:
        ts = float(item.get("ts") or time.time())
        model = str(item.get("model") or "")
        tok_in = int(item.get("tok_in") or 0)
        tok_cached = int(item.get("tok_cached") or 0)
        tok_out = int(item.get("tok_out") or 0)
        prepared.append((
            str(item.get("source")), str(item.get("source_id")),
            str(item.get("channel") or "other"), model, tok_in, tok_cached, tok_out,
            cost_of(ts, model, tok_in, tok_cached, tok_out), ts,
            json.dumps(item["meta"], ensure_ascii=False) if item.get("meta") else None,
            day_of(ts)))
    added = 0
    with _LOCK:
        init_db()
        conn = _connect()
        try:
            for (source, source_id, channel, model, tok_in, tok_cached, tok_out,
                 money, ts, meta, day) in prepared:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO usage_records"
                    "(source, source_id, channel, model, tok_in, tok_cached, tok_out,"
                    " cost, ts, meta) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (source, source_id, channel, model, tok_in, tok_cached, tok_out,
                     money, ts, meta))
                if cur.rowcount <= 0:
                    continue
                conn.execute(
                    "INSERT INTO usage_daily(day, source, model, tok_in, tok_cached, tok_out, cost)"
                    " VALUES(?,?,?,?,?,?,?)"
                    " ON CONFLICT(day, source, model) DO UPDATE SET"
                    " tok_in=tok_in+excluded.tok_in,"
                    " tok_cached=tok_cached+excluded.tok_cached,"
                    " tok_out=tok_out+excluded.tok_out, cost=cost+excluded.cost",
                    (day, source, model, tok_in, tok_cached, tok_out, money))
                added += 1
            conn.commit()
            return added
        finally:
            conn.close()


def record(source: str, source_id, channel: str, model: str,
           tok_in: int = 0, tok_cached: int = 0, tok_out: int = 0,
           ts: float | None = None, meta: dict | None = None) -> bool:
    """记一笔；source_id 重复就跳过。返回 True 表示这次真的新增了。"""
    return record_many([{
        "source": source, "source_id": source_id, "channel": channel, "model": model,
        "tok_in": tok_in, "tok_cached": tok_cached, "tok_out": tok_out,
        "ts": ts, "meta": meta}]) > 0


def last_source_id(source: str) -> int:
    """某个来源已经收进来的最大上游主键，采集器用它当游标。"""
    init_db()
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT COALESCE(MAX(CAST(source_id AS INTEGER)), 0) FROM usage_records"
            " WHERE source = ?", (str(source),)).fetchone()
        return int(row[0] or 0)
    finally:
        conn.close()


def _range_start(range_name: str) -> float:
    now = time.time()
    if range_name in ("today", "", None):
        lt = time.localtime(now)
        return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))
    if range_name == "7d":
        return now - 7 * 86400
    if range_name == "30d":
        return now - 30 * 86400
    try:
        return now - float(range_name) * 86400
    except (TypeError, ValueError):
        return now - 86400


def _balance_supported() -> tuple[bool, str]:
    """余额能不能算：判断逻辑只有一份，在 llm_pick.balance_supported。

    余额查的是 DeepSeek 官方接口，模型换成别家就对不上号；这里只做转发，
    以后要支持别家也只改那一处。
    """
    try:
        from lib import llm_pick

        return llm_pick.balance_supported()
    except Exception:  # noqa: BLE001 - 判断不了就按原行为（显示余额）
        return True, ""


def summary(range_name: str = "today", with_balance: bool = True) -> dict:
    """按时段汇总：总数 + 按来源 / 按渠道 / 按模型拆开；顺带带上余额观测。

    两个口径要分开看：`cost` 是本机按价目表估的，`balance.observed_today` 是官方余额
    真的掉了多少。差得多说明价目表该校准，或者有其它调用没经过这台机器。
    """
    since = _range_start(range_name)
    init_db()
    conn = _connect()
    try:
        total = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(tok_in),0), COALESCE(SUM(tok_cached),0),"
            " COALESCE(SUM(tok_out),0), COALESCE(SUM(cost),0)"
            " FROM usage_records WHERE ts >= ?", (since,)).fetchone()
        by_source = conn.execute(
            "SELECT source, COUNT(*), COALESCE(SUM(tok_in+tok_cached+tok_out),0),"
            " COALESCE(SUM(cost),0) FROM usage_records WHERE ts >= ?"
            " GROUP BY source ORDER BY 4 DESC", (since,)).fetchall()
        by_channel = conn.execute(
            "SELECT channel, COUNT(*), COALESCE(SUM(tok_in+tok_cached+tok_out),0),"
            " COALESCE(SUM(cost),0) FROM usage_records WHERE ts >= ?"
            " GROUP BY channel ORDER BY 4 DESC", (since,)).fetchall()
        by_model = conn.execute(
            "SELECT model, COUNT(*), COALESCE(SUM(tok_in+tok_cached+tok_out),0),"
            " COALESCE(SUM(cost),0) FROM usage_records WHERE ts >= ?"
            " GROUP BY model ORDER BY 4 DESC", (since,)).fetchall()
    finally:
        conn.close()

    def rows(items):
        return [{"name": r[0], "calls": int(r[1]), "tokens": int(r[2]),
                 "cost": round(float(r[3]), 6)} for r in items]

    result = {
        "ok": True,
        "range": str(range_name or "today"),
        "since": round(since, 1),
        "now": round(time.time(), 1),
        "calls": int(total[0] or 0),
        "tokens": int((total[1] or 0) + (total[2] or 0) + (total[3] or 0)),
        "tok_in": int(total[1] or 0),
        "tok_cached": int(total[2] or 0),
        "tok_out": int(total[3] or 0),
        "cost": round(float(total[4] or 0), 6),
        "by_source": rows(by_source),
        "by_channel": rows(by_channel),
        "by_model": rows(by_model),
    }
    if with_balance:
        state = balance_state()
        supported, note = _balance_supported()
        state["supported"] = supported
        if not supported:
            # 模型不是 DeepSeek：官方余额对不上号，别把旧数字当成本模型的余额展示
            state["ok"] = False
            state["hint"] = note
        result["balance"] = state
    return result


def record_balance(total: float, granted: float = 0.0, topped_up: float = 0.0,
                   currency: str = "CNY", ts: float | None = None) -> dict:
    """记一次余额快照，并按和上一次的差值分类。

    官方余额接口只给快照、不给流水，所以：余额**下降**算观测消费，**上升**算充值/赠金
    （单独记，不冲抵已有消费），持平记 same，第一次记 first（不知道之前发生了什么）。
    """
    total = float(total)
    ts = float(ts if ts is not None else time.time())
    init_db()
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT total FROM usage_balance ORDER BY id DESC LIMIT 1").fetchone()
            if row is None:
                delta, kind = 0.0, "first"
            else:
                delta = round(total - float(row[0]), 8)
                kind = "spend" if delta < -1e-9 else ("topup" if delta > 1e-9 else "same")
            conn.execute(
                "INSERT INTO usage_balance(ts, currency, total, granted, topped_up, delta, kind)"
                " VALUES(?,?,?,?,?,?,?)",
                (ts, str(currency or "CNY"), total, float(granted or 0.0),
                 float(topped_up or 0.0), delta, kind))
            conn.commit()
            return {"total": total, "delta": delta, "kind": kind, "ts": ts}
        finally:
            conn.close()


def adjust_balance(total: float, note: str = "") -> dict:
    """手动校正余额：只把「当前真实余额」记进快照，不计入观测消费/充值。

    用在两种时候：官方接口读不到、或者充值和赠金混在一起分不清。delta 记 0，
    所以 `-SUM(delta) WHERE delta<0` 这类统计不会把它当成一天花掉的钱。
    """
    total = float(total)
    ts = time.time()
    init_db()
    with _LOCK:
        conn = _connect()
        try:
            row = conn.execute(
                "SELECT total FROM usage_balance ORDER BY id DESC LIMIT 1").fetchone()
            previous = float(row[0]) if row else total
            conn.execute(
                "INSERT INTO usage_balance(ts, currency, total, granted, topped_up, delta, kind)"
                " VALUES(?,?,?,?,?,?,?)",
                (ts, "CNY", total, 0.0, 0.0, 0.0, "manual"))
            conn.commit()
        finally:
            conn.close()
    log = f"手动校正余额：{previous:.2f} → {total:.2f}" + (f"（{note[:40]}）" if note else "")
    return {"ok": True, "total": total, "previous": previous, "at": ts, "note": log}


def balance_state() -> dict:
    """余额现状 + 观测到的累计消费 / 充值。

    观测只能从第一张快照开始算（之前没有对照），所以额外给一个 `since` 和
    `estimate_since`（同一时间窗的本机估算），两个口径才能真正对比。
    """
    init_db()
    conn = _connect()
    try:
        last = conn.execute(
            "SELECT ts, currency, total, granted, topped_up FROM usage_balance"
            " ORDER BY id DESC LIMIT 1").fetchone()
        if last is None:
            return {"ok": False, "reason": "还没有余额快照"}
        first_ts = conn.execute(
            "SELECT ts FROM usage_balance ORDER BY id LIMIT 1").fetchone()[0]
        midnight = _range_start("today")
        spend_all = conn.execute(
            "SELECT COALESCE(-SUM(delta),0) FROM usage_balance WHERE delta < 0").fetchone()[0]
        topup_all = conn.execute(
            "SELECT COALESCE(SUM(delta),0) FROM usage_balance WHERE delta > 0").fetchone()[0]
        spend_today = conn.execute(
            "SELECT COALESCE(-SUM(delta),0) FROM usage_balance"
            " WHERE delta < 0 AND ts >= ?", (midnight,)).fetchone()[0]
        estimate_since = conn.execute(
            "SELECT COALESCE(SUM(cost),0) FROM usage_records WHERE ts >= ?",
            (float(first_ts),)).fetchone()[0]
    finally:
        conn.close()
    return {
        "ok": True,
        "at": round(float(last[0]), 1),
        "since": round(float(first_ts), 1),
        "currency": last[1],
        "total": round(float(last[2]), 4),
        "granted": round(float(last[3]), 4),
        "topped_up": round(float(last[4]), 4),
        # 官方口径：由余额观测得出（不含其它厂商，也不含同一刷新间隔内的对冲）
        "observed_spend": round(float(spend_all), 4),
        "observed_topup": round(float(topup_all), 4),
        "observed_today": round(float(spend_today), 4),
        # 和 observed_today 同窗口的本机估算，用来判断价目表准不准
        "estimate_since": round(float(estimate_since), 4),
    }


def prune(detail_days: int = 90, daily_days: int = 365, keep_max: int = 20000,
          archive_path: str | None = None) -> dict:
    """超期/超量明细归档后删除，日汇总保留一年。

    对齐参考实现（小鲸鱼挂件）的保留策略：明细 90 天或最多 2 万条，逐日汇总 365 天。
    归档写在 data/usage_archive.jsonl，删之前先写，出问题还能捞回来。
    """
    init_db()
    path = archive_path or os.path.join(DATA_DIR, "usage_archive.jsonl")
    cutoff = time.time() - detail_days * 86400
    day_cutoff = day_of(time.time() - daily_days * 86400)
    conn = _connect()
    try:
        old = conn.execute(
            "SELECT ts, source, source_id, channel, model, tok_in, tok_cached, tok_out, cost"
            " FROM usage_records WHERE ts < ?", (cutoff,)).fetchall()
        # 条数上限：按 id 升序，超出 keep_max 的最老那些一起归档
        total = conn.execute("SELECT COUNT(*) FROM usage_records").fetchone()[0]
        overflow = max(0, int(total) - int(keep_max))
        extra = []
        if overflow:
            extra = conn.execute(
                "SELECT ts, source, source_id, channel, model, tok_in, tok_cached, tok_out, cost"
                " FROM usage_records ORDER BY id LIMIT ?", (overflow,)).fetchall()
        rows = old + [r for r in extra if r not in old]
        if rows:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "a", encoding="utf-8") as handle:
                handle.writelines(
                    json.dumps({"ts": r[0], "source": r[1], "source_id": r[2], "channel": r[3],
                                "model": r[4], "tok_in": r[5], "tok_cached": r[6],
                                "tok_out": r[7], "cost": r[8]}, ensure_ascii=False) + "\n"
                    for r in rows)
            for r in rows:
                conn.execute("DELETE FROM usage_records WHERE ts = ? AND source = ? AND source_id = ?",
                             (r[0], r[1], r[2]))
        removed_daily = conn.execute(
            "SELECT COUNT(*) FROM usage_daily WHERE day < ?", (day_cutoff,)).fetchone()[0]
        conn.execute("DELETE FROM usage_daily WHERE day < ?", (day_cutoff,))
        conn.commit()
    finally:
        conn.close()
    return {"archived": len(rows), "daily_removed": int(removed_daily)}


def recalc_costs() -> int:
    init_db()
    with _LOCK:
        conn = _connect()
        try:
            rows = conn.execute(
                "SELECT id, model, tok_in, tok_cached, tok_out, ts FROM usage_records"
            ).fetchall()
            for row_id, model, tok_in, tok_cached, tok_out, ts in rows:
                conn.execute(
                    "UPDATE usage_records SET cost = ? WHERE id = ?",
                    (cost_of(ts, model, tok_in, tok_cached, tok_out), row_id))
            conn.execute("DELETE FROM usage_daily")
            conn.execute(
                "INSERT INTO usage_daily(day, source, model, tok_in, tok_cached, tok_out, cost)"
                " SELECT day, source, model, SUM(tok_in), SUM(tok_cached), SUM(tok_out), SUM(cost)"
                " FROM (SELECT date(ts,'unixepoch','localtime') AS day, source, model,"
                " tok_in, tok_cached, tok_out, cost FROM usage_records)"
                " GROUP BY day, source, model")
            conn.commit()
            return len(rows)
        finally:
            conn.close()


def last(limit: int = 1) -> dict:
    """最近几笔明细，控制台/状态栏/气泡用。带 id，调用方可以拿它当游标。"""
    init_db()
    conn = _connect()
    try:
        rows = conn.execute(
            "SELECT id, ts, source, channel, model, tok_in, tok_cached, tok_out, cost"
            " FROM usage_records ORDER BY id DESC LIMIT ?", (int(limit),)).fetchall()
    finally:
        conn.close()
    items = [{"id": int(r[0]), "ts": round(float(r[1]), 3), "source": r[2], "channel": r[3],
              "model": r[4], "tok_in": int(r[5]), "tok_cached": int(r[6]), "tok_out": int(r[7]),
              "cost": round(float(r[8]), 6)} for r in rows]
    return {"ok": True, "items": items, "last": items[0] if items else None}


if __name__ == "__main__":
    # 改了 data/prices.json 之后想让历史账跟着重算：python -m lib.usage --recalc
    import sys as _sys

    if "--recalc" in _sys.argv:
        count = recalc_costs()
        print(f"已按当前价目表重算 {count} 条明细，日汇总已重建")
        print(summary("today"))
    else:
        print("用法：python -m lib.usage --recalc   （按 data/prices.json 重算历史花费）")
