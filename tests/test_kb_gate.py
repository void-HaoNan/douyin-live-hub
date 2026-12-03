"""知识库门控（D1）的测试：解说关着就不查游戏资料，除非把 game.kb_gate 关掉。

不碰真实文件：解说开关用 monkeypatch 顶掉，功能开关指到临时目录。
"""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import screen_vision  # noqa: E402
from lib import features  # noqa: E402


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="dsh-kbgate-")
    real_file = features.FILE
    real_commentary = screen_vision.commentary_on
    failures = []
    try:
        features.FILE = os.path.join(tmp, "features.json")

        def write_features(value):
            data = {} if value is None else {"game.kb_gate": value}
            with open(features.FILE, "w", encoding="utf-8") as handle:
                json.dump(data, handle)

        # 解说开着 → 允许查（不论门控开关）
        screen_vision.commentary_on = lambda: True
        write_features(None)          # 默认 game.kb_gate=True
        if not screen_vision.game_kb_enabled():
            failures.append("解说开着却被门控挡住")
        write_features(False)
        if not screen_vision.game_kb_enabled():
            failures.append("门控关掉后应始终允许")

        # 解说关着 → 默认不允许查
        screen_vision.commentary_on = lambda: False
        write_features(True)
        if screen_vision.game_kb_enabled():
            failures.append("解说关着却仍然允许查游戏资料（D1 没落实）")

        # 解说关着 + 门控关掉 → 允许（排查模式）
        write_features(False)
        if not screen_vision.game_kb_enabled():
            failures.append("门控关掉后解说关着也该允许（绕过开关）")

        # 提示词层面：解说关着时不能出现「游戏真实数据」那套解说提示词
        screen_vision.commentary_on = lambda: False
        write_features(True)
        prompt = screen_vision._vision_prompt("", {})
        if "【游戏真实数据" in prompt or "当搭子" in prompt:
            failures.append(f"解说关着还在用解说提示词：{prompt[:60]!r}")
        if "实时屏幕" not in prompt:
            failures.append(f"解说关着应该退回普通屏幕描述：{prompt[:60]!r}")
    finally:
        features.FILE = real_file
        screen_vision.commentary_on = real_commentary
        shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 知识库门控：解说关着不查游戏资料（提示词退回普通描述），game.kb_gate 可绕过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
