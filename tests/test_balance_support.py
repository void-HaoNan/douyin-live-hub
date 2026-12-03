"""余额支持判断的测试：只有 DeepSeek 才算，别家给提示。纯函数，不联网。

跑法：
    python -X utf8 tests/test_balance_support.py
"""
from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib import llm_pick

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


CASES = [
    ("AstrBot 的 deepseek 提供商", {"id": "deepseek/deepseek-flash",
                                    "base": "https://api.deepseek.com/v1",
                                    "model": "deepseek-flash"}, True),
    ("自填 deepseek", {"id": "自定义", "base": "https://api.deepseek.com",
                       "model": "deepseek-chat"}, True),
    ("自填硅基流动 qwen", {"id": "自定义", "base": "https://api.siliconflow.cn/v1",
                          "model": "Qwen/Qwen3-VL-8B-Instruct"}, False),
    ("自填智谱 glm", {"id": "自定义", "base": "https://open.bigmodel.cn/api/paas/v4",
                      "model": "glm-4-flash"}, False),
]


def main() -> int:
    real = llm_pick.chat_conn
    real_setting = llm_pick._setting_text
    try:
        for name, conn, expect in CASES:
            llm_pick.chat_conn = lambda _pid, _c=conn: dict(_c)
            llm_pick._setting_text = lambda _key: ""
            ok, note = llm_pick.balance_supported()
            check(f"{name} → {'支持' if expect else '不支持'}",
                  ok is expect and (bool(note) != expect), f"{ok} / {note}")

        # 没配自填、也读不到提供商：沿用原来的行为（照旧显示余额）
        llm_pick.chat_conn = lambda _pid: {}
        llm_pick._setting_text = lambda _key: ""
        ok, note = llm_pick.balance_supported()
        check("什么都没配时照旧显示余额", ok is True and note == "", f"{ok} / {note}")

        # 读设置炸了：不能显示一个错的余额
        def boom(_key):
            raise RuntimeError("设置文件坏了")

        llm_pick.chat_conn = lambda _pid: {"id": "x", "base": "https://x", "model": "x"}
        llm_pick._setting_text = boom
        ok, note = llm_pick.balance_supported()
        check("配置读不到时不显示余额", ok is False and "读不到" in note, f"{ok} / {note}")
    finally:
        llm_pick.chat_conn = real
        llm_pick._setting_text = real_setting

    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("余额支持判断测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
