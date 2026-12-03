"""插件的记账入口必须用 HttpLedger（读中台 /usage/*），不能自己扫库算钱。

用最小 astrbot 桩把真的 main.py 加载进来，直接调它自己的 _ledger()，
断言返回的是 HttpLedger；中台在跑的话再确认能拿到今日合计。
"""
import os
import sys
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.environ.get("DOUYIN_PLUGIN_DIR",
                            r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live")


def install_stubs() -> None:
    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    sys.modules["astrbot"] = pkg

    class _Logger:
        def info(self, *_a, **_k):
            pass

        def warning(self, *_a, **_k):
            pass

        def error(self, *_a, **_k):
            pass

        def debug(self, *_a, **_k):
            pass

    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    api.logger = _Logger()
    sys.modules["astrbot.api"] = api
    pkg.api = api

    class _Any:
        def __init__(self, *_a, **_k):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *_a, **_k: (lambda fn: fn)

    event = types.ModuleType("astrbot.api.event")
    event.AstrMessageEvent = type("AstrMessageEvent", (_Any,), {})
    event.MessageChain = type("MessageChain", (_Any,), {})
    event.filter = _Filter()
    sys.modules["astrbot.api.event"] = event

    comps = types.ModuleType("astrbot.api.message_components")
    comps.Plain = type("Plain", (_Any,), {})
    comps.Record = type("Record", (_Any,), {})
    sys.modules["astrbot.api.message_components"] = comps

    platform = types.ModuleType("astrbot.api.platform")

    def _make(name):
        cls = type(name, (_Any,), {})
        setattr(platform, name, cls)
        return cls

    platform.__getattr__ = _make
    platform.register_platform_adapter = lambda *_a, **_k: (lambda cls: cls)
    sys.modules["astrbot.api.platform"] = platform

    star = types.ModuleType("astrbot.api.star")
    star.Context = type("Context", (_Any,), {})
    star.Star = type("Star", (_Any,), {})
    star.register = lambda *_a, **_k: (lambda cls: cls)
    sys.modules["astrbot.api.star"] = star


def main() -> int:
    path = os.path.join(PLUGIN_DIR, "main.py")
    if not os.path.isfile(path):
        print(f"跳过：没找到插件 {PLUGIN_DIR}")
        return 0
    install_stubs()
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)

    import importlib.util
    spec = importlib.util.spec_from_file_location("plugin_billing_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)

    # 插件是用 lib 目录加到 sys.path 再 `import billing` 的（模块名就是 billing），
    # 这里要跟它一样，否则 isinstance 会拿到另一份模块对象
    lib_dir = os.path.join(ROOT, "lib")
    if lib_dir not in sys.path:
        sys.path.insert(0, lib_dir)
    import billing

    class _Fake:
        _ledger_obj = None

    ledger = module.DouyinLiveAdapter._ledger(_Fake())
    if ledger is None:
        print("失败：_ledger() 没建出账本")
        return 1
    if not isinstance(ledger, billing.HttpLedger):
        print(f"失败：账本是 {type(ledger).__name__}，应该走 HttpLedger")
        return 1
    if not isinstance(ledger, billing.Ledger):
        print("失败：HttpLedger 没有复用 Ledger 的文案/策略")
        return 1

    hub = str(getattr(ledger, "hub", ""))
    print("账本类型:", type(ledger).__name__, "| 中台:", hub)
    try:
        tokens, money = ledger.day_total()
        print(f"从 /usage/summary 拿到今日合计：{tokens} tok / ¥{money:.4f}")
    except Exception as error:  # noqa: BLE001 - 中台没起时这条测试只验类型
        print(f"（中台没起或读不到，只验类型）：{str(error)[:80]}")
    print("PASS 插件气泡记账走中台 /usage/*（不再自己扫 provider_stats）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
