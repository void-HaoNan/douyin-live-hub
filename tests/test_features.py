"""功能开关的最小测试：默认值、覆盖、字符串写法。"""
import json
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import features  # noqa: E402


def main() -> int:
    path = os.path.join(ROOT, "data", "features.json")
    backup = path + ".test-backup"
    if os.path.isfile(path):
        os.replace(path, backup)
    try:
        assert features.on("voice.direct") is True
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"voice.direct": "false", "usage.service": "true"}, handle)
        assert features.on("voice.direct") is False
        assert features.on("usage.service") is True
        assert features.on("game.kb_gate") is True      # 未覆盖按默认
        assert features.all()["voice.direct_web"] is True
        print("PASS 功能开关：默认/覆盖/字符串写法/全量")
    finally:
        if os.path.isfile(backup):
            os.replace(backup, path)
        elif os.path.isfile(path):
            os.remove(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
