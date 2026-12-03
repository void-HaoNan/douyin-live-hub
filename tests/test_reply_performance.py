"""回复频率、上下文与实际输出的耦合契约；全部使用临时配置。"""
from __future__ import annotations

import os
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import reply_performance, settings
from lib.settings_session import SettingsSession


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache.update({"mtime": None, "data": {}})

        for level, profile, limit in (("quiet", "minimal", 1), ("normal", "balanced", 3),
                                      ("chatty", "full", 4)):
            actual = reply_performance.effective({"chat.frequency": level,
                                                   "voice.context_profile": profile})
            if actual["frequency"] != level or actual["context_profile"] != profile:
                failures.append(f"频率和上下文没有对应：{actual}")
            if actual["sentence_limit"] != limit:
                failures.append(f"{level} 回复句数应为 {limit}，实际 {actual['sentence_limit']}")

        changes = reply_performance.coupled_changes("chat.frequency", "chatty",
                                                     {"chat.auto_frequency": False})
        if changes.get("voice.context_profile") != "full" or changes.get("voice.direct_context") != 40:
            failures.append(f"爱说没有联动完整上下文：{changes}")
        changes = reply_performance.coupled_changes("voice.context_profile", "minimal",
                                                     {"chat.auto_frequency": False})
        if changes.get("chat.frequency") != "quiet":
            failures.append(f"精简上下文没有反向联动安静档：{changes}")
        if reply_performance.coupled_changes("voice.context_profile", "custom", {}):
            failures.append("自定义上下文不应伪造频率档位")

        with mock.patch("lib.speech_pace.auto_level", return_value="chatty"):
            actual = reply_performance.effective({"chat.auto_frequency": True,
                                                   "chat.frequency": "quiet",
                                                   "voice.context_profile": "minimal"})
        if actual["frequency"] != "chatty" or actual["context_profile"] != "full" \
                or actual["sentence_limit"] != 4:
            failures.append(f"自动调频没有联动实际输出：{actual}")

        settings.update_many({"chat.recall": True, "chat.auto_frequency": False,
                              "chat.frequency": "quiet", "chat.min_gap": 45})
        actual = reply_performance.effective()
        if actual["active_gap"] != 135:
            failures.append(f"安静档最终主动间隔应为 135 秒，实际 {actual['active_gap']}")
        if not reply_performance.enabled():
            failures.append("chat.recall 开且间隔 >0 时 enabled() 仍为假")
        shown = reply_performance.describe()
        for token in ("主动发言开", "间隔 135 秒", "回复最多 1 句", "精简上下文"):
            if token not in shown:
                failures.append(f"describe 缺少「{token}」：{shown}")
        from lib import speech_gate

        if speech_gate._gap() != 135:
            failures.append(f"speech_gate 没有只消费最终 active_gap：{speech_gate._gap()}")

        settings.update_many({"chat.recall": False})
        if reply_performance.enabled():
            failures.append("chat.recall 关闭时 enabled() 仍为真")
        shown = reply_performance.describe()
        if "主动发言关" not in shown or "间隔 135 秒" not in shown:
            failures.append(f"关闭时 describe 没有显示真实开关/最终间隔：{shown}")

        settings.update_many({"chat.recall": True, "chat.min_gap": 0,
                              "chat.frequency": "quiet"})
        if reply_performance.enabled():
            failures.append("active_gap=0 时 enabled() 仍为真")
        shown = reply_performance.describe()
        if "主动发言关" not in shown or "间隔 0 秒" not in shown:
            failures.append(f"间隔 0 时 describe 不对：{shown}")

        session = SettingsSession()
        session.set("chat.frequency", "chatty")
        if session.get("voice.context_profile") != "full" or session.get("voice.direct_context") != 40:
            failures.append("编辑会话没有同时更新频率和上下文")
        session.set("voice.context_profile", "minimal")
        if session.get("chat.frequency") != "quiet":
            failures.append("上下文档位没有反向更新频率")
        session.set("live.total_chars", 333)
        if session.get("voice.context_profile") != "custom":
            failures.append("手动细项没有进入自定义")
        expected_changes = sorted(session.changed_keys())
        if session.save() != expected_changes:
            failures.append("保存结果与实际变化不一致")
        if settings.get("voice.context_profile") != "custom" or settings.get("live.total_chars") != 333:
            failures.append("自定义上下文保存失败")

        changed = settings.update_many({"chat.frequency": "chatty"})
        if "voice.context_profile" not in changed or settings.get("voice.context_profile") != "full":
            failures.append("底层直接写频率没有联动上下文")

        import fun_recall
        import live_context

        settings.update_many({"chat.min_gap": 0, "chat.auto_frequency": False})
        if speech_gate._gap() != 0 or speech_gate.allow("test", now=999999):
            failures.append("主动间隔 0 没有禁止主动发言")
        if fun_recall.enabled():
            failures.append("主动间隔 0 时主动挑梗仍在运行")

        settings.update_many({"voice.context_profile": "custom", "live.screen_chars": 0,
                              "voice.direct_context": 1})
        if live_context._int_setting("live.screen_chars", 40) != 0:
            failures.append("屏幕描述 0 字被旧默认值覆盖")
        if live_context._context_limit() != 1:
            failures.append("最近对话条数 1 被旧下限覆盖")

        settings.update_many({"live.total_chars": 150, "live.danmaku_count": 1})
        live_context.reset()
        live_context._screen_now = lambda: ("", 0.0)
        live_context._desktop_now = lambda: ("", 0.0)
        live_context._request_judge = lambda *_args: None
        now = 1700000000.0
        live_context.feed('{"type":"chat","nickname":"甲","text":"第一句","ts":1700000000}')
        live_context.feed('{"type":"chat","nickname":"乙","text":"第二句","ts":1700000000}')
        built = live_context.build(now)
        if built["budget"]["limit"] != 150:
            failures.append("现场接口仍报告旧总预算")
        if not any("丢 1 条" in item for item in built["dropped"]):
            failures.append("现场弹幕溢出没有按当前上限计算")

        live_context._CONN.update({"conn": None, "at": 0.0})
        with mock.patch("lib.llm_pick.chat_conn",
                        return_value={"base": "https://test", "key": "test", "model": "chosen-model"}):
            conn = live_context._chat_conn()
        if conn.get("model") != "chosen-model":
            failures.append("现场判断模型没有使用统一的聊天连接解析")

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("回复性能测试通过：频率 / 上下文 / 回复句数 / 自动调频 / 0 间隔")
    return 0


if __name__ == "__main__":
    sys.exit(main())
