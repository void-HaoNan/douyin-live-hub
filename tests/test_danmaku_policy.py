"""弹幕回复配额测试：多与观众互动之后，三档的条数和门槛都要达标。

danmaku.py 依赖 astrbot 的 logger 和 plugin_state，这里用最小桩导入。
"""
import importlib.util
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN = r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live"
sys.path.insert(0, PLUGIN)
sys.path.insert(0, ROOT)

# 最小 astrbot 桩
pkg = types.ModuleType("astrbot")
pkg.__path__ = []
sys.modules["astrbot"] = pkg
api = types.ModuleType("astrbot.api")


class _Logger:
    def info(self, *a, **k):
        pass

    warning = info
    error = info
    debug = info


api.logger = _Logger()
sys.modules["astrbot.api"] = api
pkg.api = api
event_mod = types.ModuleType("astrbot.api.event")


class _Event:
    def __init__(self, *a, **k):
        pass

    async def send(self, *a, **k):
        return None


event_mod.AstrMessageEvent = _Event
event_mod.MessageChain = type("MessageChain", (), {})
sys.modules["astrbot.api.event"] = event_mod


def load_danmaku():
    spec = importlib.util.spec_from_file_location("danmaku_under_test",
                                                  os.path.join(PLUGIN, "danmaku.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules["danmaku_under_test"] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    failures = []
    module = load_danmaku()
    policy = module.DanmakuMixin._traffic_policy.__get__(object(), module.DanmakuMixin)

    low = policy(3)
    if low["mode"] != "low" or low["budget"] < 6:
        failures.append(f"低人流保底应至少 6 条：{low}")

    mid = policy(15)
    if mid["mode"] != "mid":
        failures.append(f"15 条/分应走 mid：{mid}")
    if mid["budget"] < 12:
        failures.append(f"mid 每分钟应至少 12 条：{mid['budget']}")
    if mid["threshold"] > 30:
        failures.append(f"mid 门槛应 ≤30：{mid['threshold']}")

    high = policy(40)
    if high["mode"] != "high":
        failures.append(f"40 条/分应走 high：{high}")
    if high["budget"] < 8:
        failures.append(f"high 每分钟应至少 8 条：{high['budget']}")
    if high["threshold"] > 40:
        failures.append(f"high 门槛应 ≤40：{high['threshold']}")

    # 人越多门槛越高，但上限不能超过 40（再多也得回）
    if not policy(25)["threshold"] > policy(10)["threshold"]:
        failures.append("mid 档门槛应随人流上升")
    if policy(26)["threshold"] != 40:
        failures.append(f"刚进 high 时门槛应 40：{policy(26)['threshold']}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 弹幕配额：低 6 / 中 12 / 高 8 条，门槛 0 / ≤30 / 40")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
