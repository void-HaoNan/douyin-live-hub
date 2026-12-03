"""中台启动时真的会去清 data/tmp（不是只写了个没人调的 clean 函数）。"""

from __future__ import annotations

import os
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import hub
from lib import apppaths


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory(prefix="hub_tmp_clean_") as root:
        tmp_dir = os.path.join(root, "data", "tmp")
        os.makedirs(tmp_dir, exist_ok=True)
        stale = os.path.join(tmp_dir, "stale.wav")
        with open(stale, "w", encoding="utf-8") as handle:
            handle.write("x" * 1024)
        old = time.time() - 3 * 24 * 60 * 60
        os.utime(stale, (old, old))

        original = apppaths.app_dir
        apppaths.app_dir = lambda: root
        try:
            hub._clean_tmp_on_start()
        finally:
            apppaths.app_dir = original

        if os.path.exists(stale):
            failures.append("启动清理没删掉过期临时文件")
        if not os.path.isdir(tmp_dir):
            failures.append("清理不该删掉 tmp 目录本身")

    # 全新包还没有 data/tmp：不该抛，直接放过
    with tempfile.TemporaryDirectory(prefix="hub_tmp_clean_missing_") as empty:
        original = apppaths.app_dir
        apppaths.app_dir = lambda: empty
        try:
            hub._clean_tmp_on_start()
        finally:
            apppaths.app_dir = original

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("中台启动清理测试通过：过期临时文件被删，目录保留")
    return 0


if __name__ == "__main__":
    sys.exit(main())
