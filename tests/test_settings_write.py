"""设置写入的测试：坏文件不能被静默覆盖，临时文件不能共用。

2026-11-08 事故：中台和控制台同时写 settings.json，共用同一个 .tmp，
内容被写坏后再被覆盖成只剩一个键，路径/密钥/识别方案全丢。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings


def main() -> int:
    failures = []
    tmp = tempfile.mkdtemp(prefix="pymss-settings-")
    old = (settings.FILE, settings.DATA_DIR, settings._LOCK_FILE)
    try:
        data_dir = os.path.join(tmp, "data")
        os.makedirs(data_dir, exist_ok=True)
        settings.DATA_DIR = data_dir
        settings.FILE = os.path.join(data_dir, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache["mtime"] = None
        settings._cache["data"] = {}

        settings.set("voice.reply", False)
        settings.set("voice.direct", False)
        with open(settings.FILE, encoding="utf-8") as handle:
            data = json.load(handle)
        if data.get("voice.reply") is not False or data.get("voice.direct") is not False:
            failures.append(f"两次真实改动应都在文件里，实际 {data}")
        if settings.get("voice.reply") is not False:
            failures.append("get() 读不到刚写的值")

        leftovers = [n for n in os.listdir(data_dir) if n.endswith(".tmp")]
        if leftovers:
            failures.append(f"不该留下临时文件：{leftovers}")

        # 文件被写坏：set() 不能把它覆盖成空
        with open(settings.FILE, "w", encoding="utf-8") as handle:
            handle.write('{"voice.reply": tr')
        settings._cache["mtime"] = None
        settings.set("screen.enabled", False)
        with open(settings.FILE, encoding="utf-8") as handle:
            fixed = json.load(handle)
        if fixed.get("screen.enabled") is not False:
            failures.append("坏文件恢复后应包含这次写的键")
        corrupt = [n for n in os.listdir(data_dir) if ".corrupt-" in n]
        if not corrupt:
            failures.append("坏文件应另存为 .corrupt-* 留证据")
    finally:
        settings.FILE, settings.DATA_DIR, settings._LOCK_FILE = old
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        shutil.rmtree(tmp, ignore_errors=True)

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"设置写入测试：{len(failures)} 项失败")
        return 1
    print("设置写入测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
