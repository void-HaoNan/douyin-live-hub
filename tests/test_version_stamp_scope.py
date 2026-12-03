"""版本戳只收自有代码，不把第三方运行时、备份或数据扫进去。"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import build_portable


def main() -> int:
    expected = {"app.py", "lib/a.py", "_deps/netease-api/node-v22.14.0-win-x64/lib/python.py",
                "_deps/netease-api/node-v22.14.0-win-x64/node_modules/npm/node_modules/node-gyp/gyp/gyp_main.py"}
    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp)
        names = expected | {
            "runtime/x.py", "_vendor/x.py", "third_party/AstrBot/x.py",
            "_deps/chorus-mw/app.py", "_deps/chorus-mw/libs_web/x.py",
            "_deps/ffmpeg/x.py", "backups/old.py",
            "data/x.py", "logs/x.py", "updates/x.py",
        }
        for name in names:
            path = target / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("# test\n", encoding="utf-8")
        got = {path.relative_to(target).as_posix()
               for path in build_portable.stamp_files(target)}
    if got != expected:
        print("失败：版本戳范围不符")
        print("  多收：", sorted(got - expected))
        print("  漏收：", sorted(expected - got))
        return 1
    print("版本戳范围测试通过：自有代码 + lib + 网易云随附文件，第三方/备份/数据排除")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
