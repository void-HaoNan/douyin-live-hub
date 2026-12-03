"""data/tmp 清理测试：只删超过一天的，当天正在用的不能动。

跑法：
    python -X utf8 tests/test_media_cache_tmp.py

背景（2026-11-09 审计）：data/tmp 是全局临时目录，RVC 分离出的 vocal_cut_*.wav
每个 8MB，实测攒了 268 个 / 915MB，从来没人清。
"""
from __future__ import annotations

import os
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from lib import media_cache


def _make(path: str, age_hours: float) -> None:
    with open(path, "wb") as handle:
        handle.write(b"x" * 1024)
    stamp = time.time() - age_hours * 3600
    os.utime(path, (stamp, stamp))


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        media_cache.TMP_DIR = tmp
        old = os.path.join(tmp, "vocal_cut_old.wav")
        fresh = os.path.join(tmp, "vocal_cut_today.wav")
        sub = os.path.join(tmp, "nested")
        os.makedirs(sub)
        nested_old = os.path.join(sub, "vocal_cut_nested.wav")
        _make(old, 48)
        _make(fresh, 1)
        _make(nested_old, 48)

        media_cache.cleanup_tmp()

        if os.path.exists(old):
            failures.append("48 小时前的临时文件没删掉")
        if os.path.exists(nested_old):
            failures.append("子目录里的旧临时文件没删掉")
        if not os.path.exists(fresh):
            failures.append("当天的临时文件被误删了（可能正在用）")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("临时目录清理测试通过：旧文件删掉、当天文件保留、子目录也覆盖")
    return 0


if __name__ == "__main__":
    sys.exit(main())
