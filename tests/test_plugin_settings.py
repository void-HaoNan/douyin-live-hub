"""适配器插件的开关读点必须读设置注册表（不读老的单开关 JSON）。

插件 main.py 依赖 astrbot 运行时，这里用最小桩把 astrbot 的几个名字补上，
把真的 main.py 加载进来，直接调它自己的 _setting_bool()；注册表指到临时目录，
不碰 data/ 下的真实设置。

插件目录不存在时跳过（换台机器/没装插件也能跑测试）。
"""
import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.environ.get("DOUYIN_PLUGIN_DIR",
                            r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live")


def install_stubs() -> None:
    """只补插件 import 时会用到的名字，不实现任何行为。"""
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


def load_plugin():
    path = os.path.join(PLUGIN_DIR, "main.py")
    if not os.path.isfile(path):
        return None
    install_stubs()
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    spec = importlib.util.spec_from_file_location("plugin_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    module = load_plugin()
    if module is None:
        print(f"跳过：没找到插件 {PLUGIN_DIR}")
        return 0

    from lib import settings

    tmp = tempfile.mkdtemp(prefix="dsh-plugin-")
    saved = (settings.DATA_DIR, settings.FILE)
    try:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        with open(settings.FILE, "w", encoding="utf-8") as handle:
            json.dump({"voice.reply": False, "screen.enabled": True,
                       "mic.reply_all": True}, handle)

        failures = []
        if module._setting_bool("voice.reply", True) is not False:
            failures.append("voice.reply 没按注册表读成 False")
        if module._setting_bool("screen.enabled", False) is not True:
            failures.append("screen.enabled 没按注册表读成 True")
        if module._setting_bool("mic.reply_all", True) is not True:
            failures.append("mic.reply_all 没按注册表读成 True")

        # 注册表里没有的键才走兜底（老文件不存在 → 用默认值）
        if module._setting_bool("desktop.enabled", False) is not False:
            failures.append("注册表缺键时应回落到默认值")

        if failures:
            print("失败：")
            for item in failures:
                print(" -", item)
            return 1
        print("PASS 插件开关读的是设置注册表：取注册表值、缺键回落默认、不依赖老文件")
        return 0
    finally:
        settings.DATA_DIR, settings.FILE = saved
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
