"""聊天活动解析契约：显式 activity 优先、旧 role 映射、.old 回退、坏行安全。

全部使用临时目录里的假聊天日志，不读写真实 data/chat_log.jsonl。
"""
from __future__ import annotations

import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import chat_activity


def _write(path: str, rows=(), raw=()) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        handle.writelines(line + "\n" for line in raw)


def _append(path: str, rows=(), raw=()) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        handle.writelines(line + "\n" for line in raw)


def main() -> int:
    failures = []

    def check(ok, message):
        if not ok:
            failures.append(message)

    # 1. 分类：activity 优先；旧 role 按已知角色映射；观众昵称也算用户。
    cases = (
        ({"activity": "user", "role": "大肥鱼"}, chat_activity.USER),
        ({"activity": "assistant", "role": "主播"}, chat_activity.ASSISTANT),
        ({"activity": "system", "role": "观众"}, chat_activity.SYSTEM),
        ({"role": "大肥鱼"}, chat_activity.ASSISTANT),
        ({"role": "肥鱼"}, chat_activity.ASSISTANT),
        ({"role": "系统"}, chat_activity.SYSTEM),
        ({"role": "主播"}, chat_activity.USER),
        ({"role": "观众"}, chat_activity.USER),
        ({"role": "某个观众"}, chat_activity.USER),
        ({"activity": "看不懂", "role": "大肥鱼"}, chat_activity.ASSISTANT),
        ({}, None),
        ({"role": ""}, None),
    )
    for row, expected in cases:
        actual = chat_activity.classify(row)
        check(actual == expected, f"分类错误：{row} 应为 {expected}，实际 {actual}")

    with tempfile.TemporaryDirectory() as tmp:
        log = os.path.join(tmp, "chat_log.jsonl")
        old = log + ".old"

        # 2. 读行：坏行/坏时间安全跳过，rows 只留非空文本，activity 已归一。
        _write(log, [
            {"ts": 100, "role": "主播", "text": "主播说"},
            {"ts": 150, "role": "大肥鱼", "text": "AI 说"},
            {"ts": 200, "role": "系统", "text": "系统说"},
            {"ts": 250, "role": "路过的观众", "text": "观众说"},
            {"ts": 300, "role": "主播", "text": ""},
        ], raw=["{", "[]", '{"ts":"坏时间","role":"主播","text":"坏"}',
                '{"ts":NaN,"role":"主播","text":"坏"}',
                '{"ts":Infinity,"role":"大肥鱼","text":"坏"}',
                "不是 json"])
        got = chat_activity.rows(path=log)
        check([row["activity"] for row in got]
              == ["user", "assistant", "system", "user"],
              f"rows 的活动类型不对：{got}")
        check([row["text"] for row in got] == ["主播说", "AI 说", "系统说", "观众说"],
              f"rows 的文本不对：{got}")

        # 3. 最后用户时间只由用户行决定；AI/系统再新也不动。
        _write(log, [
            {"ts": 100, "role": "主播", "text": "用户"},
            {"ts": 900, "role": "大肥鱼", "text": "AI"},
            {"ts": 950, "role": "系统", "text": "系统"},
        ])
        check(chat_activity.last_user_ts(path=log) == 100,
              f"AI/系统行重置了用户静默：{chat_activity.last_user_ts(path=log)}")
        _append(log, [{"ts": 300, "role": "观众", "text": "又来一条"}])
        check(chat_activity.last_user_ts(path=log) == 300,
              "新的用户行没有推进最后用户时间")

        # 4. 显式 activity 优先：主播说但标成 assistant 不算用户；标成 user 的 AI 算用户。
        _append(log, [
            {"ts": 400, "activity": "assistant", "role": "主播", "text": "AI 代播"},
            {"ts": 500, "activity": "system", "role": "观众", "text": "系统通知"},
        ])
        check(chat_activity.last_user_ts(path=log) == 300,
              "显式 assistant/system 被当成用户活动")
        _append(log, [{"ts": 600, "activity": "user", "role": "大肥鱼", "text": "用户"}])
        check(chat_activity.last_user_ts(path=log) == 600,
              "显式 user 没有推进最后用户时间")

        # 5. .old 回退：当前文件没有用户行时，用上一份日志的最后用户时间。
        _write(log, [{"ts": 900, "role": "大肥鱼", "text": "只有 AI"}])
        _write(old, [
            {"ts": 650, "role": "主播", "text": "旧用户"},
            {"ts": 660, "role": "大肥鱼", "text": "旧 AI"},
        ])
        check(chat_activity.last_user_ts(path=log) == 650,
              f".old 回退失败：{chat_activity.last_user_ts(path=log)}")
        # 当前文件整份为空时，rows 也回退到 .old。
        _write(log)
        old_rows = chat_activity.rows(path=log)
        check([row["text"] for row in old_rows] == ["旧用户", "旧 AI"],
              f"空当前日志没有回退 .old：{old_rows}")

        # 6. 文件不存在 / 没有用户行：返回 None，不伪造 0。
        missing = os.path.join(tmp, "missing.jsonl")
        check(chat_activity.rows(path=missing) == [], "缺失日志应返回空行")
        check(chat_activity.last_user_ts(path=missing) is None,
              "缺失日志不应伪造最后用户时间")
        check(chat_activity.silent_seconds(now=1000, path=missing) is None,
              "没有用户记录时静默时间应为 None")

        # 7. 静默秒数只按用户行算。
        _write(log, [
            {"ts": 970, "role": "主播", "text": "用户"},
            {"ts": 999, "role": "大肥鱼", "text": "AI"},
        ])
        check(chat_activity.silent_seconds(now=1000, path=log) == 30,
              f"静默秒数不对：{chat_activity.silent_seconds(now=1000, path=log)}")

    if failures:
        for item in failures:
            print("  [失败]", item)
        return 1
    print("聊天活动测试通过：分类 / 旧 role / .old 回退 / 坏行 / 用户静默")
    return 0


if __name__ == "__main__":
    sys.exit(main())
