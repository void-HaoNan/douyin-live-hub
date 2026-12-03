"""记账采集：把各来源的用量搬进 lib/usage.py 的库里，算钱和存储都在那边。

采集源（一个源一个函数，新增来源不改别处）：
- astrbot：轮询 AstrBot 的 provider_stats（**只读**打开），按自增 id 游标增量拉取
- direct：插件直连模型时自己 POST /usage/report，hub 直接写库（不走这里）
- balance：每 60 秒查一次官方余额，按相邻差值反推「观测消费 / 充值」两个口径
- 以后加 tts / asr / vision：写一个同签名的 collect_*()，在 SOURCES 里登记

门控：features.on("usage.service")，关掉就整条线程不启动。
"""
from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
import urllib.request

import config

HERE = os.path.dirname(os.path.abspath(__file__))
from lib import features, usage
from logger import get_logger

log = get_logger("usage")
SOURCE = "astrbot"
BATCH = 2000        # 一次最多搬多少行（第一次启动要补历史，别一口气卡住中台）
INTERVAL = 5.0      # 用量轮询间隔，秒（气泡要在 0.5 秒轮询里尽快看到，别拖到 15 秒）
BALANCE_INTERVAL = 60.0   # 余额刷新间隔，秒（官方接口只给快照，太密没意义）
PRUNE_INTERVAL = 86400.0  # 归档检查间隔，一天一次

_STATE = {"thread": None, "stop": None}
_LAST_BALANCE = {"at": 0.0, "total": None}


_DB_WARN = {"at": 0.0, "reason": ""}


def _db_candidates() -> list:
    """AstrBot 数据库可能在哪：配置 → 设置里的 AstrBot 根目录 → 用户目录 → 包内。"""
    cands = [str(config.load().get("astrbot_db") or "")]
    try:
        from lib import settings

        root = str(settings.get("path.astrbot_root") or "")
        if root:
            cands.append(os.path.join(root, "data", "data_v4.db"))
    except Exception:  # noqa: BLE001, S110 - 读不到设置就跳过这条
        pass
    cands.append(os.path.join(os.path.expanduser("~"), "data", "data_v4.db"))
    cands.append(os.path.join(HERE, "data", "data_v4.db"))
    return [item for item in cands if item]


def astrbot_db_path() -> str:
    """找一个真实存在的 AstrBot 数据库；一个都没有返回空串（调用方限流提示）。"""
    for path in _db_candidates():
        if os.path.isfile(path):
            return path
    return ""


def status() -> dict:
    """给 /health 和界面看的：记账到底接上没有。"""
    path = astrbot_db_path()
    return {"ok": bool(path), "path": path,
            "reason": "" if path else (_DB_WARN["reason"] or "找不到 AstrBot 数据库")}


def _open_astrbot():
    path = astrbot_db_path()
    if not path:
        raise FileNotFoundError("配置里没有 astrbot_db")
    uri = "file:" + path.replace("\\", "/") + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=5)


def collect_astrbot(limit: int = BATCH) -> int:
    """把 provider_stats 里比游标新的行搬进 usage.db，返回这次新增多少行。"""
    cursor = usage.last_source_id(SOURCE)
    try:
        conn = _open_astrbot()
        rows = conn.execute(
            "SELECT id, umo, start_time, COALESCE(provider_model,''),"
            " COALESCE(token_input_other,0), COALESCE(token_input_cached,0),"
            " COALESCE(token_output,0) FROM provider_stats"
            " WHERE id > ? ORDER BY id LIMIT ?", (cursor, int(limit))).fetchall()
        conn.close()
    except Exception as error:  # noqa: BLE001 - 读不到上游不能让中台挂掉
        # 找不到库是配置问题，不是每秒都值得刷：最多每小时提示一次（实装刷了 413 条）
        _DB_WARN["reason"] = f"读 AstrBot 用量表失败：{str(error)[:80]}"
        if time.time() - _DB_WARN["at"] > 3600:
            _DB_WARN["at"] = time.time()
            log.warning("%s（之后一小时不再提示）", _DB_WARN["reason"])
        return 0
    if not rows:
        return 0

    items = []
    for row_id, umo, start_time, model, tok_in, tok_cached, tok_out in rows:
        items.append({
            "source": SOURCE, "source_id": row_id, "channel": usage.channel_of(umo),
            "model": model, "tok_in": tok_in, "tok_cached": tok_cached, "tok_out": tok_out,
            "ts": float(start_time or 0) or time.time(),
            "meta": {"umo": str(umo or "")[:80]},
        })
    try:
        return usage.record_many(items)
    except Exception as error:  # noqa: BLE001 - 一批写失败下一轮还会重试
        log.warning(f"记账写入失败（{len(items)} 行）：{str(error)[:120]}")
        return 0


SOURCES = {"astrbot": collect_astrbot}


def fetch_balance() -> dict | None:
    """查一次官方余额。成功返回快照，失败返回 None（调用方沿用上次的值，不报错）。

    key 从 cmd_config.json 里取（和 lib/billing.py 同一套来源），不在这里再写一份。
    """
    try:
        from lib import billing
        key = billing._deepseek_key()
    except Exception as error:  # noqa: BLE001 - 取不到 key 就是没配，按「不采」处理
        log.warning(f"读 DeepSeek key 失败：{str(error)[:100]}")
        return None
    if not key:
        return None
    try:
        request = urllib.request.Request(
            "https://api.deepseek.com/user/balance",
            headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=10) as response:
            data = json.loads(response.read().decode("utf-8", "ignore"))
        infos = data.get("balance_infos") or []
        cny = next((i for i in infos if i.get("currency") == "CNY"), None) \
            or (infos[0] if infos else {})
        return {
            "currency": str(cny.get("currency") or "CNY"),
            "total": float(cny.get("total_balance") or 0.0),
            "granted": float(cny.get("granted_balance") or 0.0),
            "topped_up": float(cny.get("topped_up_balance") or 0.0),
        }
    except Exception as error:  # noqa: BLE001 - 网络抖动就沿用上次余额
        log.warning(f"查余额失败，沿用上次值：{str(error)[:120]}")
        return None


def poll_balance() -> dict | None:
    """查一次余额并入库；余额上升记充值（不冲抵消费），下降记观测消费。

    只支持 DeepSeek：当前聊天模型是别家时直接跳过（官方余额对不上号，查了也会误导）。
    """
    try:
        from lib import llm_pick

        supported, note = llm_pick.balance_supported()
    except Exception:  # noqa: BLE001 - 判断不了就照旧查
        supported, note = True, ""
    if not supported:
        _LAST_BALANCE.update({"at": time.time(), "skip": note})
        return None
    data = fetch_balance()
    if data is None:
        return None
    try:
        result = usage.record_balance(data["total"], data["granted"],
                                      data["topped_up"], data["currency"])
    except Exception as error:  # noqa: BLE001 - 写库失败下一轮再写
        log.warning(f"余额入库失败：{str(error)[:120]}")
        return None
    _LAST_BALANCE.update({"at": time.time(), "total": data["total"]})
    if result["kind"] == "topup":
        log.info(f"余额上升 ¥{result['delta']:.2f}，记为充值/赠金（不冲抵已有消费）")
    elif result["kind"] == "spend" and result["delta"] <= -0.01:
        log.debug(f"余额下降 ¥{-result['delta']:.4f}，累计观测消费")
    return result


def poll_once() -> int:
    """跑一轮采集；第一次启动要补历史，按批连续搬，直到追平。"""
    total = 0
    for _ in range(10):          # 最多连续搬 10 批，避免一次占太久（每批 BATCH 行）
        added = collect_astrbot()
        total += added
        if added < BATCH:
            break
    return total


def start(interval: float = INTERVAL) -> bool:
    """起采集线程（幂等）。功能开关关着就不起。返回是否在跑。"""
    if not features.on("usage.service"):
        log.info("记账服务未启用（features.usage.service=false）")
        return False
    if _STATE["thread"] is not None and _STATE["thread"].is_alive():
        return True
    usage.ensure_price_file()
    usage.init_db()
    stop = threading.Event()
    _STATE["stop"] = stop

    def loop():
        last_balance = 0.0
        last_prune = 0.0
        while not stop.is_set():
            try:
                added = poll_once()
                if added:
                    log.info(f"记账：新增 {added} 条用量")
            except Exception as error:  # noqa: BLE001 - 采集线程不能因为一次异常就死
                log.warning(f"记账采集异常：{str(error)[:160]}")
            try:
                now = time.time()
                if now - last_balance >= BALANCE_INTERVAL:
                    poll_balance()
                    last_balance = now
                if now - last_prune >= PRUNE_INTERVAL:
                    stats = usage.prune()
                    if stats["archived"] or stats["daily_removed"]:
                        log.info(f"记账归档：明细 {stats['archived']} 条、"
                                 f"日汇总 {stats['daily_removed']} 天")
                    last_prune = now
            except Exception as error:  # noqa: BLE001 - 余额/归档失败不影响用量采集
                log.warning(f"余额或归档失败：{str(error)[:160]}")
            stop.wait(interval)

    thread = threading.Thread(target=loop, name="usage-collector", daemon=True)
    _STATE["thread"] = thread
    thread.start()
    log.info(f"记账服务已启动：用量每 {interval:.0f} 秒、余额每 {BALANCE_INTERVAL:.0f} 秒")
    return True


def stop() -> None:
    stop_event = _STATE.get("stop")
    if stop_event is not None:
        stop_event.set()
    _STATE["thread"] = None
    _STATE["stop"] = None
