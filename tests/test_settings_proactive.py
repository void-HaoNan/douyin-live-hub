"""主动发言设置：单一开关/间隔、custom 保留与不再截断 600 秒。"""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import reply_performance, settings
from lib.settings_session import SettingsSession


def _fresh(tmp: str) -> None:
    settings.DATA_DIR = tmp
    settings.FILE = os.path.join(tmp, "settings.json")
    settings._LOCK_FILE = settings.FILE + ".lock"
    settings._cache.update({"mtime": None, "data": {}})


def main() -> int:
    failures = []

    def check(condition, message):
        if not condition:
            failures.append(message)

    with tempfile.TemporaryDirectory() as tmp:
        _fresh(tmp)
        settings.update_many({"chat.frequency": "quiet", "voice.context_profile": "balanced",
                              "chat.min_gap": 45, "chat.recall": True,
                              "chat.auto_frequency": False})

        # 同一次保存：显式 custom + 手改细项必须完整保留，不能被 frequency 联动回 full。
        settings.update_many({"chat.frequency": "chatty", "voice.context_profile": "custom",
                              "voice.direct_context": 12, "live.total_chars": 333})
        check(settings.get("voice.context_profile") == "custom",
              "同一次保存把 custom 覆盖回了 " + str(settings.get("voice.context_profile")))
        check(settings.get("voice.direct_context") == 12,
              "同一次保存把用户手改的对话条数覆盖了：" + str(settings.get("voice.direct_context")))
        check(settings.get("live.total_chars") == 333,
              "同一次保存把用户手改的总字数覆盖了：" + str(settings.get("live.total_chars")))
        check(settings.get("chat.frequency") == "chatty",
              "显式 custom 时仍应保留用户选择的 frequency=chatty")

        # 显式非 custom 档位才反推频率，并写回该档位的细项。
        settings.update_many({"chat.frequency": "chatty", "voice.context_profile": "minimal"})
        check(settings.get("voice.context_profile") == "minimal",
              "显式 minimal 没有生效")
        check(settings.get("chat.frequency") == "quiet",
              "显式 minimal 没有反推为安静档：" + str(settings.get("chat.frequency")))
        check(settings.get("voice.direct_context") == 8,
              "显式 minimal 没有写回对话条数：" + str(settings.get("voice.direct_context")))
        check(settings.get("live.total_chars") == 220,
              "显式 minimal 没有写回总字数：" + str(settings.get("live.total_chars")))

        # 只改一个上下文细项时，和 SettingsSession 一样切到 custom。
        settings.update_many({"voice.context_profile": "balanced"})
        settings.update_many({"live.total_chars": 444})
        check(settings.get("voice.context_profile") == "custom",
              "单独手改细项没有切到 custom：" + str(settings.get("voice.context_profile")))
        check(settings.get("live.total_chars") == 444,
              "单独手改细项没有保存：" + str(settings.get("live.total_chars")))

        # SettingsSession 的保存顺序（先档位、后 custom、再细项）结果必须一致。
        settings.update_many({"voice.context_profile": "balanced"})
        session = SettingsSession()
        session.set("chat.frequency", "chatty")
        session.set("voice.context_profile", "custom")
        session.set("voice.direct_context", 12)
        session.set("live.total_chars", 333)
        session.save()
        check(settings.get("voice.context_profile") == "custom",
              "编辑会话保存后 custom 被覆盖回 " + str(settings.get("voice.context_profile")))
        check(settings.get("voice.direct_context") == 12,
              "编辑会话保存后对话条数被覆盖：" + str(settings.get("voice.direct_context")))
        check(settings.get("live.total_chars") == 333,
              "编辑会话保存后总字数被覆盖：" + str(settings.get("live.total_chars")))

        # 主动间隔不再有 600 秒硬截断；最终生效值完全由 reply_performance 计算。
        settings.update_many({"chat.frequency": "chatty", "voice.context_profile": "full"})
        try:
            settings.update_many({"chat.min_gap": 900})
        except ValueError as error:
            failures.append("主动间隔 900 秒被拒绝：" + str(error))
            settings.update_many({"chat.min_gap": 600})
        actual = reply_performance.effective()
        expected_gap = 900 * {"quiet": 3.0, "normal": 1.0, "chatty": 0.6}[actual["frequency"]]
        check(abs(actual["active_gap"] - expected_gap) < 0.001,
              f"最终主动间隔不是统一计算结果：{actual['active_gap']} != {expected_gap}")
        check(settings.NUMERIC_BOUNDS["chat.min_gap"][1] > 600,
              "主动间隔的界面上限仍然卡在 600 秒")

        # 间隔 0 表示暂停全部，统一结果必须是 0。
        settings.update_many({"chat.min_gap": 0})
        check(reply_performance.effective()["active_gap"] == 0,
              "主动间隔 0 没有被统一结果当成暂停")
        check("主动发言关" in reply_performance.describe()
              and "间隔 0 秒" in reply_performance.describe(),
              "间隔 0 的说明没有显示主动发言关闭")

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("主动发言设置测试通过：custom 保留 / 档位反推 / 会话保存 / 900 秒与 0 间隔")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
