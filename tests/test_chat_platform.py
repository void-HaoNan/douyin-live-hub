"""对话平台字段回归：写入端给每条记录打 platform，读取端对旧记录放行。

跑法：
    python -X utf8 tests/test_chat_platform.py

两段都跑真代码，不做字符串比对：
- 写入端：最小 astrbot 桩加载插件真 main.py，调真 `_log_chat` 写临时文件；
- 读取端：加载 对话面板.py，用同一份临时文件喂 ChatLogView，看它到底显示哪几条。

背景：2026-11-07 之前 chat_log.jsonl 没有 platform 字段，面板读取时默认当抖音，
双平台切到 B站 就被全部过滤掉，整窗空白（实测 2483 条、0 条带 platform）。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import sys
import tempfile
import types

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.environ.get("DOUYIN_PLUGIN_DIR",
                            r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live")


def install_stubs() -> None:
    """最小 astrbot 桩：只够 import main.py，不启动任何平台适配器。"""
    pkg = types.ModuleType("astrbot")
    pkg.__path__ = []
    sys.modules["astrbot"] = pkg

    class _Logger:
        def info(self, *args, **kwargs):
            pass

        warning = info
        error = info
        debug = info

    api = types.ModuleType("astrbot.api")
    api.__path__ = []
    api.logger = _Logger()
    sys.modules["astrbot.api"] = api
    pkg.api = api

    class _Any:
        def __init__(self, *args, **kwargs):
            pass

    class _Filter:
        def __getattr__(self, _name):
            return lambda *args, **kwargs: (lambda fn: fn)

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
    platform.register_platform_adapter = lambda *args, **kwargs: (lambda cls: cls)
    platform.__getattr__ = lambda name: type(name, (_Any,), {})
    sys.modules["astrbot.api.platform"] = platform

    star = types.ModuleType("astrbot.api.star")
    star.Context = type("Context", (_Any,), {})
    star.Star = type("Star", (_Any,), {})
    star.register = lambda *args, **kwargs: (lambda cls: cls)
    sys.modules["astrbot.api.star"] = star


def load_module(name: str, path: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    failures: list[str] = []
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)

    tmpdir = tempfile.mkdtemp(prefix="chat_platform_")
    log_path = os.path.join(tmpdir, "chat_log.jsonl")

    # ---------- 写入端：插件真 _log_chat ----------
    install_stubs()
    plugin = load_module("plugin_chat_under_test", os.path.join(PLUGIN_DIR, "main.py"))
    plugin.CHAT_LOG = log_path
    adapter = plugin.DouyinLiveAdapter

    class _Fake:
        pass

    fake = _Fake()
    adapter._log_chat(fake, "观众A", "抖音来的", "live", "douyin")
    adapter._log_chat(fake, "观众B", "B站来的", "live", "bilibili")
    adapter._log_chat(fake, "观众C", "没传平台", "live")      # 没传 → 用最近一次直播源
    blank = _Fake()                                          # 缓存也没有 → 按抖音
    adapter._log_chat(blank, "观众E", "默认抖音", "live")
    # 历史记录：2026-11-07 之前插件写的行，没有 platform 字段
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(json.dumps({"ts": 1794013000.0, "role": "观众D", "channel": "live",
                                 "text": "旧记录"}, ensure_ascii=False) + "\n")

    with open(log_path, "r", encoding="utf-8") as handle:
        rows = [json.loads(line) for line in handle if line.strip()]
    # 最后一行是故意写进去的历史记录（没有 platform），只查插件新写的四行
    missing = [row.get("text") for row in rows[:-1] if "platform" not in row]
    if missing:
        failures.append(f"这些记录没写 platform：{missing}")
    got = [row.get("platform") for row in rows]
    want = ["douyin", "bilibili", "bilibili", "douyin", None]
    if got != want:
        failures.append(f"platform 写出来不对：{got}（应为 {want}）")

    # ---------- 读取端：对话面板真 ChatLogView ----------
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])  # noqa: F841 - 离屏也要有实例
    panel = load_module("panel_under_test", os.path.join(ROOT, "对话面板.py"))
    panel.LOG = log_path

    def shown(platform: str) -> str:
        view = panel.ChatLogView(compact=True, channel="live", platform=platform)
        try:
            return view.toPlainText()
        finally:
            view.timer.stop()
            view.deleteLater()

    bili = shown("bilibili")
    if "B站来的" not in bili:
        failures.append(f"B站栏没显示 B站消息：{bili!r}")
    if "抖音来的" in bili:
        failures.append(f"B站栏混进了抖音消息：{bili!r}")
    if "旧记录" not in bili:
        failures.append("B站栏把没有 platform 的历史记录滤掉了（就是这次要修的空面板）")

    douyin = shown("douyin")
    if "抖音来的" not in douyin:
        failures.append(f"抖音栏没显示抖音消息：{douyin!r}")
    if "B站来的" in douyin:
        failures.append(f"抖音栏混进了 B站消息：{douyin!r}")
    if "旧记录" not in douyin:
        failures.append("抖音栏把历史记录滤掉了")

    every = shown("")
    for needle in ("抖音来的", "B站来的", "旧记录"):
        if needle not in every:
            failures.append(f"不筛平台时少了「{needle}」")

    # ---------- 悬浮窗：切平台时内容也要重读，不能只换左上角图标 ----------
    win = panel.ChatWindow(channel="live", platform="douyin")
    try:
        texts = [item[1] for item in win._items]
        if "B站来的" in texts:
            failures.append("悬浮窗初始是抖音，却把 B站消息也读进来了")
        win.set_platform("bilibili")
        texts = [item[1] for item in win._items]
        if "B站来的" not in texts:
            failures.append(f"悬浮窗切到 B站 后没显示 B站消息：{texts[-5:]}")
        if "抖音来的" in texts:
            failures.append(f"悬浮窗切到 B站 后还留着抖音消息：{texts[-5:]}")
    finally:
        win.hide()
        win.deleteLater()

    # ---------- 过滤函数本身：大小写、空值、缺字段 ----------
    cases = [
        ({"platform": "bilibili"}, "bilibili", True),
        ({"platform": "douyin"}, "bilibili", False),
        ({}, "bilibili", True),
        ({"platform": None}, "douyin", True),
        ({"platform": "BiliBili"}, "bilibili", True),
        ({"platform": "douyin"}, "", True),
    ]
    for item, platform, expect in cases:
        if panel.platform_allows(item, platform) is not expect:
            failures.append(f"platform_allows({item!r}, {platform!r}) 应为 {expect}")

    shutil.rmtree(tmpdir, ignore_errors=True)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 对话平台字段：写入端每条带 platform（含无参回退），"
          "B站/抖音栏只显示自己那路，历史无字段记录两边放行")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
