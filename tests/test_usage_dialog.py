"""记账明细：纯格式化函数的测试（不启 Qt）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from console_dialogs import usage_groups, usage_headline, usage_records


def main() -> int:
    failures = []
    summary = {
        "cost": 0.8237, "calls": 342, "tokens": 1_255_312, "tok_cached": 900_000,
        "by_source": [{"name": "astrbot", "calls": 181, "cost": 0.6175},
                      {"name": "direct", "calls": 161, "cost": 0.2057}],
        "by_model": [{"name": "deepseek-flash", "calls": 342, "cost": 0.8232}],
        "by_channel": [{"name": "live", "calls": 300, "cost": 0.7},
                       {"name": "mic", "calls": 42, "cost": 0.12}],
    }
    items = [{"ts": 1793857224.5, "source": "direct", "channel": "live",
              "tok_in": 585, "tok_out": 97, "cost": 0.000973},
             {"ts": 1793857157.2, "source": "astrbot", "channel": "live",
              "tok_in": 1620, "tok_out": 10, "cost": 0.001742}]

    head = usage_headline(summary)
    if head.get("cost") != "¥0.82" or head.get("calls") != "342" or head.get("hit") != "72%":
        failures.append(f"顶部数字不对：{head}")
    if head.get("tokens") != "1,255,312":
        failures.append(f"token 千分位不对：{head.get('tokens')}")
    empty = usage_headline({"cost": 0, "calls": 0, "tokens": 0})
    if empty.get("cost") != "¥0.00" or empty.get("hit") != "0%":
        failures.append(f"空数据不对：{empty}")

    groups = {title: entries for title, _note, entries in usage_groups(summary)}
    if ("AstrBot", 181, 0.6175) not in groups.get("按来源", []):
        failures.append(f"来源行不对：{groups.get('按来源')}")
    if ("麦克风", 42, 0.12) not in groups.get("按通道", []):
        failures.append(f"通道中文名不对：{groups.get('按通道')}")
    if ("deepseek-flash", 342, 0.8232) not in groups.get("按模型", []):
        failures.append(f"模型行不对：{groups.get('按模型')}")
    if len(groups) != 3:
        failures.append(f"应该正好三组：{list(groups)}")

    records = usage_records(items)
    if len(records) != 2:
        failures.append(f"明细条数不对：{len(records)}")
    else:
        when, where, tokens, cost = records[0]
        if not (when.count(":") == 2 and where == "直连 / 直播弹幕" and tokens == "585 / 97"):
            failures.append(f"明细行不对：{records[0]}")
        if cost != "¥0.0010":
            failures.append(f"金额格式不对：{cost}")

    if usage_records([]) != []:
        failures.append("空明细应返回空列表")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 记账明细：顶部数字、三组维度、明细行、空数据都正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
