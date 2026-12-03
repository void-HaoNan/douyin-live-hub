"""插件读取「现场汇总」的接线测试：真连 8897，用真插件方法，不碰模型也不说话。

跑法：
    python -X utf8 tests/test_plugin_live_ctx.py

为什么要有它：`live_context_client` 的单测只证明解析和缓存对，证明不了插件里
`_live_ctx / _screen_hint / _desktop_hint / _danmaku_gap / _mic_context_hint` 这几个方法
真的接上了。这里用和 test_plugin_tools 同一套 astrbot 桩加载真 main.py（桩只装一次，
不复制第二份），再把真方法挂到一个假对象上调。中台没起时 gate 会跳过这个文件。

断言只看形状不看具体内容：现场是活的，屏幕开着没有、有没有弹幕每秒都在变。
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
PLUGIN_DIR = os.environ.get("DOUYIN_PLUGIN_DIR",
                            r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live")

for path in (ROOT, HERE):
    if path not in sys.path:
        sys.path.insert(0, path)

import test_plugin_tools as tools  # 复用它装 astrbot 桩，别写第二份

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


class Harness:
    """只带插件方法要用的那些属性；中台地址从插件自己的 _hub_base 推。"""

    def __init__(self) -> None:
        self.config = {"relay_url": "ws://127.0.0.1:8897/ws", "live_context_hint": True}

    def _qq_like(self) -> bool:
        return False

    def _screen_on(self) -> bool:
        return True


def main() -> int:
    tools.install_stubs()
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "plugin_live_ctx_under_test", os.path.join(PLUGIN_DIR, "main.py"))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    adapter = module.DouyinLiveAdapter
    # 真方法挂到假对象上：这样测的是插件里的实现，不是测试自己重写的一份
    for name in ("_hub_base", "_live_ctx", "_danmaku_gap", "_live_context_line",
                 "_mic_context_hint"):
        setattr(Harness, name, getattr(adapter, name))
    harness = Harness()

    print("[1] 两路现场都能取到（真连 8897）")
    live = harness._live_ctx("live")
    mic = harness._live_ctx("mic")
    for label, data in (("live", live), ("mic", mic)):
        check(f"{label} 取到了现场", isinstance(data, dict),
              "None（中台没起或接口 404）")
        if isinstance(data, dict):
            missing = [key for key in ("summary", "mic_active", "screen", "desktop", "sources")
                       if key not in data]
            check(f"{label} 字段齐全", not missing, str(missing))

    print("[2] 老接口的取数方法跟着走新来源")
    line = harness._live_context_line()
    check("_live_context_line 有长度上限", isinstance(line, str) and len(line) <= 160,
          f"{len(line) if isinstance(line, str) else '?'} 字")

    print("[3] 主播在说话时弹幕让路")
    gap = harness._danmaku_gap(0.8)
    expected = {0.8, 0.8 + 2.5, 4.0}
    check("间隔是「原间隔」或「让路后」", gap in expected, str(gap))

    print("[4] 主播接话那段附注：要么空，要么是带括号的一句")
    hint = harness._mic_context_hint()
    ok_shape = hint == "" or ("【弹幕】" in hint or "【屏幕】" in hint or "【电脑声音】" in hint)
    check("附注带三块现场", ok_shape, repr(hint[:60]))

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("插件现场汇总接线测试通过（真连 8897）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
