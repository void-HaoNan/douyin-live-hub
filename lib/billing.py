"""直播记账：token、钱、官方余额，一套实现，控制台和插件都调这里。

口径照抄开源工具 dsh-cost-row（价目表来自 DeepSeek 官方文档）：
- deepseek-flash：缓存命中 0.02/0.04，未命中 1/2，输出 4/8（元/百万，空闲/高峰）
- deepseek-v4-pro：命中 0.15/0.30，未命中 4.5/9，输出 13.5/27
- 高峰＝北京时间工作日 9:00-12:00、14:00-18:00；其余（含周末、法定节假日）半价

展示策略（消息多就汇总，消息少就逐条）：
- 稀疏：最近 60 秒结算不超过 2 轮 → 每轮都弹「本轮 + 余额 + 今日」
- 密集：超过 2 轮 → 攒起来，每 45 秒或满 10 轮弹一次汇总
"""
from __future__ import annotations

import json
import os
import sqlite3
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# AstrBot 的数据跟着用户走，不写死盘符：C:\Users\<谁> 就是 ~
HOME = os.path.expanduser("~")
DB_PATH = os.path.join(HOME, "data", "data_v4.db")
CONFIG_PATH = os.path.join(HOME, "data", "cmd_config.json")

PRICES = {
    "deepseek-v4-pro": {"hit": (0.15, 0.30), "miss": (4.5, 9.0), "out": (13.5, 27.0)},
    "default": {"hit": (0.02, 0.04), "miss": (1.0, 2.0), "out": (4.0, 8.0)},
}

SPARSE_WINDOW = 60.0      # 统计「最近一分钟几轮」的窗口
SPARSE_MAX_ROUNDS = 2     # 不超过这个数就逐条显示
SUMMARY_EVERY = 45.0      # 密集时最快多久汇总一次
SUMMARY_ROUNDS = 10       # 或者攒够这么多轮就汇总


def is_peak(ts: float) -> bool:
    """北京时间工作日 9-12、14-18 为高峰；其余时段（含周末）半价。"""
    lt = time.localtime(ts)
    if lt.tm_wday >= 5:
        return False
    hour = lt.tm_hour
    return (9 <= hour < 12) or (14 <= hour < 18)


def cost(ts: float, model: str, new: int, cached: int, out: int) -> float:
    table = PRICES.get(str(model or "").lower(), PRICES["default"])
    index = 1 if is_peak(ts) else 0
    return (new / 1e6 * table["miss"][index]
            + cached / 1e6 * table["hit"][index]
            + out / 1e6 * table["out"][index])


def _open_db():
    uri = "file:" + DB_PATH.replace("\\", "/") + "?mode=ro"
    return sqlite3.connect(uri, uri=True, timeout=3)


def _deepseek_key() -> str:
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as handle:
            cfg = json.load(handle)
    except Exception:
        return ""
    for source in (cfg.get("provider_sources") or []):
        if "deepseek" in str(source.get("id") or "").lower():
            raw = source.get("key")
            if isinstance(raw, list):
                return str(raw[0]) if raw else ""
            return str(raw or "")
    return ""


def _k(count: int) -> str:
    """大数字压短：12,345 → 12.3k，别让气泡被数字撑爆。"""
    value = int(count or 0)
    if value >= 1000:
        return "%.1fk" % (value / 1000.0)
    return f"{value:,}"


class Ledger:
    """按会话记账：拉新增调用、算钱、按流量决定怎么展示。"""

    def __init__(self, umo_like: str = "%!直播间%"):
        # 2026-11-03：平台改名后会话号从 douyin_live!直播间 变成 live_room!直播间，
        # 旧默认值 %douyin_live!% 一条都匹配不到，记账一直是 0。
        # 两种都会话号都含「!直播间」，用它做前缀最稳。
        self.umo_like = umo_like
        # 用自增 id 当游标：按时间游标会漏掉「请求开始早、落库晚」的那条
        # 记已结算到的行 id：每次只看「比它新」的记录，不会重复计账
        self.cursor = self._max_id()
        self.rounds: list[tuple] = []      # (ts, tokens, money, calls)
        self._balance = None
        self._balance_at = 0.0
        self._day_cache = (0.0, 0, 0.0)    # (at, tokens, money)
        self._pending_tokens = 0
        self._pending_money = 0.0
        self._pending_rounds = 0
        self._last_summary_at = 0.0

    # ---------- 数据 ----------
    def _max_id(self) -> int:
        try:
            conn = _open_db()
            row = conn.execute("SELECT COALESCE(MAX(id),0) FROM provider_stats").fetchone()
            conn.close()
            return int(row[0] or 0)
        except Exception:
            return 0

    def has_new_rows(self) -> bool:
        """有没有比上次结算更新的记录（不限会话：别的平台也可能刚花钱）。"""
        try:
            conn = _open_db()
            row = conn.execute("SELECT MAX(id) FROM provider_stats").fetchone()
            conn.close()
            newest = int(row[0] or 0) if row else 0
            return newest > self.cursor
        except Exception:
            return False

    def _pull(self) -> tuple[int, float, int]:
        """把游标之后的新调用拉出来，返回 (tokens, money, calls)。"""
        try:
            conn = _open_db()
            rows = conn.execute(
                "SELECT start_time, COALESCE(token_input_other,0), COALESCE(token_input_cached,0), "
                "COALESCE(token_output,0), COALESCE(provider_model,''), id "
                "FROM provider_stats WHERE umo LIKE ? AND id > ?",
                (self.umo_like, self.cursor)).fetchall()
            conn.close()
        except Exception:
            return 0, 0.0, 0
        if not rows:
            return 0, 0.0, 0
        tokens = sum(r[1] + r[2] + r[3] for r in rows)
        money = sum(cost(r[0], r[4], r[1], r[2], r[3]) for r in rows)
        self.cursor = max(int(r[5] or 0) for r in rows)
        return tokens, money, len(rows)

    def day_total(self) -> tuple[int, float]:
        """今天（24 小时）这个会话的总用量和花费；十秒缓存，别每次都扫表。"""
        at, tokens, money = self._day_cache
        if time.time() - at < 10 and at:
            return tokens, money
        try:
            conn = _open_db()
            rows = conn.execute(
                "SELECT start_time, COALESCE(token_input_other,0), COALESCE(token_input_cached,0), "
                "COALESCE(token_output,0), COALESCE(provider_model,'') FROM provider_stats "
                "WHERE umo LIKE ? AND start_time > ?",
                (self.umo_like, time.time() - 86400)).fetchall()
            conn.close()
        except Exception:
            return tokens, money
        tokens = sum(r[1] + r[2] + r[3] for r in rows)
        money = sum(cost(r[0], r[4], r[1], r[2], r[3]) for r in rows)
        self._day_cache = (time.time(), tokens, money)
        return tokens, money

    def day_split(self) -> dict:
        """今天的花费按来源拆开：直播 / QQ 群 / 其它。直播间和群分开记账，别混一起。"""
        try:
            conn = _open_db()
            rows = conn.execute(
                "SELECT umo, start_time, COALESCE(token_input_other,0), COALESCE(token_input_cached,0), "
                "COALESCE(token_output,0), COALESCE(provider_model,'') FROM provider_stats "
                "WHERE start_time > ?",
                (time.time() - 86400,)).fetchall()
            conn.close()
        except Exception:
            return {"live": 0.0, "qq": 0.0, "other": 0.0}
        out = {"live": 0.0, "qq": 0.0, "other": 0.0}
        for umo, ts, miss, hit, out_tokens, model in rows:
            money = cost(ts, model, miss, hit, out_tokens)
            umo = str(umo or "")
            if "!直播间" in umo:
                out["live"] += money
            elif ":GroupMessage:" in umo or ":FriendMessage:" in umo:
                out["qq"] += money
            else:
                out["other"] += money
        return {key: round(value, 2) for key, value in out.items()}

    def balance(self) -> str:
        """官方余额（五分钟缓存）。"""
        if self._balance is not None and time.time() - self._balance_at < 300:
            return self._balance
        key = _deepseek_key()
        if not key:
            return self._balance or ""
        try:
            import urllib.request
            request = urllib.request.Request(
                "https://api.deepseek.com/user/balance",
                headers={"Authorization": "Bearer " + key, "Accept": "application/json"})
            with urllib.request.urlopen(request, timeout=8) as response:
                data = json.loads(response.read().decode("utf-8", "ignore"))
            infos = data.get("balance_infos") or []
            cny = next((i for i in infos if i.get("currency") == "CNY"), None) or (infos[0] if infos else {})
            value = str(cny.get("total_balance") or "").strip()
        except Exception:
            value = ""
        if value:
            self._balance = value
            self._balance_at = time.time()
        return self._balance or ""

    # ---------- 记账与展示 ----------
    def settle(self) -> str:
        """结算一轮，返回要弹的气泡文案；空串表示这一轮不打扰。"""
        tokens, money, calls = self._pull()
        if tokens <= 0:
            return ""
        now = time.time()
        self.rounds.append((now, tokens, money, calls))
        if len(self.rounds) > 200:
            self.rounds = self.rounds[-200:]
        self._pending_tokens += tokens
        self._pending_money += money
        self._pending_rounds += 1

        recent = [r for r in self.rounds if now - r[0] <= SPARSE_WINDOW]
        dense = len(recent) > SPARSE_MAX_ROUNDS
        if not dense:
            self._pending_tokens = self._pending_money = 0
            self._pending_rounds = 0
            self._last_summary_at = now
            return self._single_text(tokens, money)

        if (now - self._last_summary_at < SUMMARY_EVERY
                and self._pending_rounds < SUMMARY_ROUNDS):
            return ""   # 人多，先攒着，别一条条刷屏
        text = self._summary_text()
        self._pending_tokens = self._pending_money = 0
        self._pending_rounds = 0
        self._last_summary_at = now
        return text

    def _tail(self) -> str:
        """公共尾巴：余额 + 今日消费。

        2026-11-12 优化：原来写「余 ¥」「今 ¥」，单字缩写对不熟的人要猜；
        改成「余额 / 今日」，金额统一两位（余额和今日都是整块的钱，不需要四位）。
        """
        parts = []
        balance = self.balance()
        if balance:
            parts.append("余额 ¥" + balance)
        _tokens, money = self.day_total()
        parts.append("今日 ¥%.2f" % money)
        return "｜".join(parts)

    def _single_text(self, tokens: int, money: float) -> str:
        """单轮：钱放前面（用户最关心），token 括起来当补充。

        原来是「本轮 40.1k tok · ¥0.0688｜余 …」，读起来要先跳过 token 才看到钱，
        而且「·」和「｜」两套分隔符混用；现在统一用「｜」，金额前置。
        """
        return "¥%.4f（%s tok）｜%s" % (money, _k(tokens), self._tail())

    def _summary_text(self) -> str:
        rounds = self._pending_rounds
        tokens = self._pending_tokens
        money = self._pending_money
        # 多轮合并时钱可能到角/元级，保留两位；和单轮的四位区分开是有意的
        return "近 %d 轮 ¥%.2f（%s tok）｜%s" % (rounds, money, _k(tokens), self._tail())


class HttpLedger(Ledger):
    """气泡账本（HTTP 版）：数字全部来自直播中台的 /usage/*。

    插件原来自己扫 AstrBot 的 provider_stats 再按 PRICES 算钱，和中台记账是两套算法，
    价目表一改两边就对不上（状态栏 ¥0.63、气泡 ¥0.09 这种）。现在只认中台：
    `/usage/last` 拿新增明细、`/usage/summary` 拿今日合计和余额。
    中台不可用时就不弹气泡（数不可信，宁可不显示）。
    """

    def __init__(self, hub_base: str = "http://127.0.0.1:8897") -> None:
        # 不走 Ledger.__init__：那边会去连 AstrBot 的 sqlite，这里根本不碰库
        self.umo_like = "%!直播间%"
        self.hub = str(hub_base or "http://127.0.0.1:8897").rstrip("/")
        self.rounds: list[tuple] = []
        self._balance = None
        self._balance_at = 0.0
        self._day_cache = (0.0, 0, 0.0)
        self._day_raw = {}
        self._pending_tokens = 0
        self._pending_money = 0.0
        self._pending_rounds = 0
        self._last_summary_at = 0.0
        self.cursor = self._max_id_http()

    # ---------- 和中台说话 ----------
    def _get(self, path: str) -> dict:
        import urllib.request
        with urllib.request.urlopen(self.hub + path, timeout=6) as response:
            return json.loads(response.read().decode("utf-8", "ignore"))

    def _items(self, limit: int = 50) -> list:
        return list(self._get(f"/usage/last?limit={int(limit)}").get("items") or [])

    def _max_id_http(self) -> int:
        try:
            items = self._items(1)
            return int(items[0].get("id") or 0) if items else 0
        except Exception:
            return 0

    # ---------- 覆盖 Ledger 的取数部分，文案和稀疏/密集策略沿用父类 ----------
    def has_new_rows(self) -> bool:
        """有没有比游标新的明细（不限会话：别的平台也可能刚花钱）。"""
        try:
            return any(int(item.get("id") or 0) > self.cursor for item in self._items(20))
        except Exception:
            return False

    def _pull(self) -> tuple[int, float, int]:
        try:
            items = self._items(100)
        except Exception:
            return 0, 0.0, 0
        new = [item for item in items if int(item.get("id") or 0) > self.cursor]
        if not new:
            return 0, 0.0, 0
        self.cursor = max(int(item.get("id") or 0) for item in new)
        tokens = sum(int(item.get("tok_in") or 0) + int(item.get("tok_cached") or 0)
                     + int(item.get("tok_out") or 0) for item in new)
        money = sum(float(item.get("cost") or 0.0) for item in new)
        return tokens, money, len(new)

    def summary(self) -> dict:
        """今日合计 + 余额，10 秒缓存，别每次结算都打一次接口。"""
        at, _tokens, _money = self._day_cache
        if at and time.time() - at < 10 and self._day_raw:
            return self._day_raw
        try:
            data = self._get("/usage/summary?range=today")
        except Exception:
            return self._day_raw or {}
        self._day_raw = data if isinstance(data, dict) else {}
        self._day_cache = (time.time(), int(data.get("tokens") or 0),
                           float(data.get("cost") or 0.0))
        return self._day_raw

    def day_total(self) -> tuple[int, float]:
        at, tokens, money = self._day_cache
        if at and time.time() - at < 10:
            return tokens, money
        data = self.summary()
        return int(data.get("tokens") or 0), float(data.get("cost") or 0.0)

    def balance(self) -> str:
        """余额用中台存的观测值，不再自己打官方接口（一分钟一次会被限流，也对不齐）。"""
        if self._balance is not None and time.time() - self._balance_at < 60:
            return self._balance
        state = self.summary().get("balance") or {}
        if state.get("ok"):
            self._balance = "%.2f" % float(state.get("total") or 0.0)
            self._balance_at = time.time()
        return self._balance or ""
