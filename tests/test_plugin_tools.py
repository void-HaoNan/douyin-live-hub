"""插件直连工具层的测试：工具表、执行、用量上报。不碰真实模型，也不真点歌。

用最小 astrbot 桩加载真 main.py，把适配器的方法挂到一个假对象上，
只走「读中台接口」这一层；点歌工具已删，不测，那会真的往直播队列里塞歌。
"""
import json
import os
import sys
import types
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.environ.get("DOUYIN_PLUGIN_DIR",
                            r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live")
HUB = "http://127.0.0.1:8897"


def install_stubs() -> None:
    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    sys.modules["astrbot"] = pkg

    class _Logger:
        def __init__(self):
            self.lines = []

        def info(self, *a, **_k):
            self.lines.append(("info", a))

        def warning(self, *a, **_k):
            self.lines.append(("warn", a))

        def error(self, *a, **_k):
            self.lines.append(("err", a))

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


class Harness:
    """只带直连工具需要的那几个方法，别的都不碰。"""

    def __init__(self, web: bool = True):
        self._web = web

    def _hub_base(self) -> str:
        return HUB

    def _voice_setting(self, key: str, default):
        return {
            "voice.direct_tools": True,
            "voice.direct_web": self._web,
            "voice.direct_context": 12,
        }.get(key, default)

    def _screen_on(self) -> bool:
        # 假对象不读真实设置：默认不开屏幕，测「屏幕关着时不该给 look_screen」
        return False

    def _qq_platform_id(self) -> str:
        # AstrBot 的会话前缀是平台实例 id（本机配置里就是「大肥鱼」），不是适配器名
        return "大肥鱼"

    _hub_get = None  # 下面从 adapter 挂过来


def main() -> int:
    install_stubs()
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)

    import importlib.util

    spec = importlib.util.spec_from_file_location("plugin_tools_under_test",
                                                  os.path.join(PLUGIN_DIR, "main.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    adapter = module.DouyinLiveAdapter

    # 注意不要把 _voice_setting 也换成适配器的实现：那样就绕过了假对象，
    # 开关读到真实注册表，测不出"关了联网还给了 web_search"这种问题
    for name in ("_hub_get", "_run_tool", "_voice_tools_enabled",
                 "_voice_web_enabled", "_voice_context_lines", "_tool_specs",
                 "_report_direct_usage"):
        setattr(Harness, name, getattr(adapter, name))

    failures = []
    harness = Harness(web=True)

    # 1) 工具表：开联网 4 个，关联网 3 个
    names = [item["function"]["name"] for item in adapter._tool_specs(harness)]
    if names != ["song_info", "game_status", "skip_song", "web_search"]:
        failures.append(f"开联网时工具表不对：{names}")
    names_off = [item["function"]["name"] for item in adapter._tool_specs(Harness(web=False))]
    if "web_search" in names_off:
        failures.append(f"关了联网还给了 web_search：{names_off}")

    # 1b) 屏幕识别开着才有 look_screen（关着时模型不该能看屏）
    screen_on = Harness(web=True)
    screen_on._screen_on = lambda: True          # type: ignore[assignment]
    names_screen = [item["function"]["name"] for item in adapter._tool_specs(screen_on)]
    if "look_screen" not in names_screen:
        failures.append(f"屏幕识别开着却没给 look_screen：{names_screen}")
    if "look_screen" in [item["function"]["name"]
                         for item in adapter._tool_specs(Harness(web=True))]:
        failures.append("屏幕识别关着却给了 look_screen")

    # 2) 上下文条数跟着设置走
    if adapter._voice_context_lines(harness) != 12:
        failures.append("voice.direct_context 没被用上")

    # 3) 游戏状态工具
    try:
        text = adapter._run_tool(harness, "game_status", {})
        print("game_status →", text[:70])
        if not text or "错" in text[:4]:
            failures.append(f"game_status 返回异常：{text!r}")
    except Exception as error:  # noqa: BLE001
        failures.append(f"game_status 抛异常：{error}")

    # 4) 查歌工具
    try:
        text = adapter._run_tool(harness, "song_info", {"query": "晴天"})
        print("song_info   →", text[:70])
        if "晴天" not in text:
            failures.append(f"song_info 没搜到晴天：{text!r}")
    except Exception as error:  # noqa: BLE001
        failures.append(f"song_info 抛异常：{error}")

    # 5) 联网工具（真打 DDG，慢一点）
    try:
        text = adapter._run_tool(harness, "web_search", {"query": "星露谷 春季作物"})
        print("web_search  →", text[:70].replace("\n", " / "))
        if "错" in text[:4]:
            failures.append(f"web_search 返回异常：{text!r}")
    except Exception as error:  # noqa: BLE001
        failures.append(f"web_search 抛异常：{error}")

    # 6) 联网关了就不该真去搜
    if "关" not in adapter._run_tool(Harness(web=False), "web_search", {"query": "x"}):
        failures.append("联网关着时 web_search 没拒绝")

    # 7) 不认识的工具要明说
    if "没有这个工具" not in adapter._run_tool(harness, "not_a_tool", {}):
        failures.append("未知工具没有明确回复")

    # 8) 用量上报：拦下请求看内容。
    #    账本由中台写，测试进程连的是源码目录的库、中台跑在交付包，直接读库会跨环境错位
    #    （以前这条一直是假红）；现在只验证「发出去的请求对不对」，不碰真实账本。
    marker = 123457
    captured = {}
    real_urlopen = urllib.request.urlopen

    class _FakeResponse:
        def read(self):
            return b'{"ok": true}'

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(request, *args, **kwargs):
        captured["url"] = getattr(request, "full_url", str(request))
        try:
            captured["body"] = json.loads((getattr(request, "data", b"") or b"{}").decode("utf-8"))
        except Exception:  # noqa: BLE001 - 解析不了就当空
            captured["body"] = {}
        return _FakeResponse()

    urllib.request.urlopen = fake_urlopen
    try:
        adapter._report_direct_usage(harness, {"prompt_tokens": marker,
                                               "prompt_cache_hit_tokens": 100,
                                               "completion_tokens": 7}, "deepseek-flash")
    finally:
        urllib.request.urlopen = real_urlopen

    body = captured.get("body") or {}
    if "/usage/report" not in str(captured.get("url") or ""):
        failures.append(f"用量上报没打到 /usage/report：{captured.get('url')}")
    elif (body.get("source") != "direct" or body.get("channel") != "live"
          or body.get("tok_cached") != 100 or body.get("tok_out") != 7
          or body.get("tok_in") != marker - 100):
        failures.append(f"上报字段不对：{body}")
    else:
        print("usage report →", body.get("source"), body.get("channel"),
              body.get("tok_in"), body.get("tok_cached"), body.get("tok_out"))

    # 9) 意图判断不能把 mic 那层包装算进去（包装里就写着「不要点歌、暂停或切歌」）
    adapter = module.DouyinLiveAdapter
    wrap = ("（皓南刚说）深度思考没调好（这是语音聊天，无论对方在跟谁说话都要回一句；"
            "不要输出 [不听]，也不要点歌、暂停或切歌、调音量，提到唱歌只当闲聊。）")
    intent = adapter._voice_intent_text(wrap)
    if "点歌" in intent or "暂停" in intent:
        failures.append(f"包装没剥干净：{intent!r}")
    if module.DouyinLiveAdapter.VOICE_DIRECT_BLOCK_RE.search(intent):
        failures.append(f"普通闲聊被判成工具意图：{intent!r}")
    real = adapter._voice_intent_text("（皓南刚说）给我点首歌（这是语音聊天，不要点歌…）")
    if not module.DouyinLiveAdapter.VOICE_DIRECT_BLOCK_RE.search(real):
        failures.append(f"真的点歌反而没判出来：{real!r}")

    # 10) 开播通知：群号转 umo（数字转成 AstrBot 的会话号，逗号/空格都能分）
    umos = adapter._notice_group_umos(harness, "123456, 789")
    if umos != ["大肥鱼:GroupMessage:123456", "大肥鱼:GroupMessage:789"]:
        failures.append(f"开播通知群号转 umo 不对：{umos}")
    if adapter._notice_group_umos(harness, "") != []:
        failures.append("开播通知：空群号应返回空列表")
    umo_passthrough = adapter._notice_group_umos(harness, "aiocqhttp:GroupMessage:42")
    if umo_passthrough != ["aiocqhttp:GroupMessage:42"]:
        failures.append(f"开播通知：已经是 umo 的应原样保留，实际 {umo_passthrough}")
    semicolon = adapter._notice_group_umos(harness, "623117997;973480978")
    if semicolon != ["大肥鱼:GroupMessage:623117997", "大肥鱼:GroupMessage:973480978"]:
        failures.append(f"开播通知：分号分隔的群号没拆开，实际 {semicolon}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 直连工具：工具表按开关裁剪 /游戏状态 /查歌 /联网 /未知工具 /用量上报入库/"
          "意图判断不吃包装")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
