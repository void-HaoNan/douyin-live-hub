"""用量记账的最小测试：防重复、计价、日汇总、渠道归类、价目表热更新。

全程在临时目录里跑（临时 usage.db + 临时 prices.json），不碰 data/。
"""
import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import usage


def _midnight() -> float:
    lt = time.localtime()
    return time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday, 0, 0, 0, 0, 0, -1))


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="dsh-usage-")
    real = (usage.DATA_DIR, usage.DB_PATH, usage.PRICE_PATH)
    try:
        usage.DATA_DIR = tmp
        usage.DB_PATH = os.path.join(tmp, "usage.db")
        usage.PRICE_PATH = os.path.join(tmp, "prices.json")
        usage._PRICE_CACHE["mtime"] = None
        usage._PRICE_CACHE["data"] = None
        usage.init_db()

        now = time.time()
        # 固定价格：off 段 input 1.0 / cached 0.02 / output 4.0 元每百万
        # 凌晨一定不在高峰段，先用凌晨的 ts 保证算价稳定
        off_ts = _midnight() + 3 * 3600

        # 1) 基本写入与计价
        ok = usage.record("astrbot", 1, "live", "deepseek-flash",
                          tok_in=1_000_000, tok_cached=1_000_000, tok_out=1_000_000,
                          ts=off_ts)
        assert ok is True
        items = usage.last()["items"]
        assert items and items[0]["cost"] == 5.02, items

        # 2) 同一个 source_id 再报一次不重复计账
        again = usage.record("astrbot", 1, "live", "deepseek-flash",
                             tok_in=1_000_000, tok_cached=1_000_000, tok_out=1_000_000,
                             ts=off_ts)
        assert again is False
        assert usage.summary("today")["calls"] == 1

        # 3) 渠道归类
        assert usage.channel_of("直播间:GroupMessage:live_room!直播间#mic") == "live"
        assert usage.channel_of("大肥鱼:GroupMessage:623117997") == "qq"
        assert usage.channel_of("") == "other"

        # 4) 按来源/渠道/模型拆分
        usage.record("direct", "d-1", "live", "deepseek-flash", tok_in=10, ts=now)
        usage.record("astrbot", 2, "qq", "deepseek-flash", tok_in=10, ts=now)
        summary = usage.summary("today")
        sources = {row["name"]: row["calls"] for row in summary["by_source"]}
        channels = {row["name"]: row["calls"] for row in summary["by_channel"]}
        assert sources == {"astrbot": 2, "direct": 1}, sources
        assert channels == {"live": 2, "qq": 1}, channels
        assert usage.last(2)["items"][0]["source"] == "astrbot"

        # 5) 游标：采集器靠它只拉新行
        assert usage.last_source_id("astrbot") == 2, usage.last_source_id("astrbot")

        # 6) 价目表热更新：把 flash 的 off 输入价改成 2.0，新记的一笔跟着变
        prices = json.loads(json.dumps(usage.DEFAULT_PRICES))
        prices["models"]["deepseek-flash"]["off"]["input"] = 2.0
        with open(usage.PRICE_PATH, "w", encoding="utf-8") as handle:
            json.dump(prices, handle)
        future = time.time() + 5
        os.utime(usage.PRICE_PATH, (future, future))
        usage.record("astrbot", 3, "live", "deepseek-flash",
                     tok_in=1_000_000, ts=off_ts)
        newest = usage.last()["items"][0]
        assert newest["cost"] == 2.0, newest

        # 7) 未知模型按 default 算，不报错
        usage.record("astrbot", 4, "other", "some-new-model", tok_in=1_000_000, ts=off_ts)
        assert usage.last()["items"][0]["cost"] >= 0.0

        # 8) 7d 汇总能包含今天
        assert usage.summary("7d")["calls"] >= 4

        # 9) 余额观测：下降=消费、上升=充值（分开记，不互相冲抵）、持平=same
        first = usage.record_balance(100.0)
        assert first["kind"] == "first", first
        spend = usage.record_balance(99.5)
        assert spend["kind"] == "spend" and abs(spend["delta"] + 0.5) < 1e-6, spend
        topup = usage.record_balance(149.5)
        assert topup["kind"] == "topup" and abs(topup["delta"] - 50.0) < 1e-6, topup
        same = usage.record_balance(149.5)
        assert same["kind"] == "same", same
        usage.record_balance(148.9)
        state = usage.balance_state()
        assert state["ok"] is True
        assert abs(state["total"] - 148.9) < 1e-6, state
        # 观测消费 = 0.5 + 0.6 = 1.1，观测充值 = 50（充值不冲抵消费）
        assert abs(state["observed_spend"] - 1.1) < 1e-6, state
        assert abs(state["observed_topup"] - 50.0) < 1e-6, state
        assert abs(state["observed_today"] - 1.1) < 1e-6, state

        # 10) 归档：90 天前的明细写进归档文件后删除，365 天前的日汇总清掉
        archive = os.path.join(tmp, "archive.jsonl")
        old_ts = time.time() - 120 * 86400
        usage.record("astrbot", 9001, "live", "deepseek-flash", tok_in=1000, ts=old_ts)
        usage.record("astrbot", 9002, "live", "deepseek-flash", tok_in=1000, ts=time.time())
        stats = usage.prune(archive_path=archive)
        assert stats["archived"] >= 1, stats
        assert os.path.isfile(archive)
        with open(archive, encoding="utf-8") as handle:
            lines = [json.loads(line) for line in handle if line.strip()]
        assert any(int(item["source_id"]) == 9001 for item in lines), lines
        assert usage.summary("30d")["calls"] >= 1

        print("PASS 记账：防重复/计价/渠道归类/拆分明细/游标/价目表热更新/未知模型兜底/"
              "余额观测/超期归档")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        usage.DATA_DIR, usage.DB_PATH, usage.PRICE_PATH = real
        usage._PRICE_CACHE["mtime"] = None
        usage._PRICE_CACHE["data"] = None
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
