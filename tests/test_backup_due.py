"""备份的限流与落盘测试：控制台退出时调 backup.run()，24 小时内只备一次。

以前 backup.py 没人调用，「定期备份」只存在于 README；现在挂到退出流程，
这些用例守两件事：间隔没到要跳过、到点了要真的拷出文件并写时间戳。
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import backup


def main() -> int:
    failures = []
    tmp = tempfile.mkdtemp(prefix="pymss-backup-")
    try:
        data_dir = os.path.join(tmp, "data")
        dest_dir = os.path.join(tmp, "backups")
        stamp_file = os.path.join(data_dir, "backup_last.json")
        os.makedirs(data_dir)
        for name in ("player_volume.json", "config.json"):
            with open(os.path.join(data_dir, name), "w", encoding="utf-8") as handle:
                handle.write('{"x": 1}')

        if not backup.due(stamp_file=stamp_file):
            failures.append("没有时间戳时应判定为「该备份了」")

        first = backup.run(data_dir=data_dir, dest_dir=dest_dir, stamp_file=stamp_file)
        if sorted(first.get("saved") or []) != ["config.json", "player_volume.json"]:
            failures.append(f"第一次应备份两个文件，实际 {first.get('saved')}")
        if not any(f.startswith("player_volume.json.") for f in os.listdir(dest_dir)):
            failures.append("备份目录里没出现 player_volume.json.<时间戳>")
        if not os.path.isfile(stamp_file):
            failures.append("没有写 backup_last.json 时间戳")

        if backup.due(stamp_file=stamp_file):
            failures.append("刚备份完不应再判定为到期")

        second = backup.run(data_dir=data_dir, dest_dir=dest_dir, stamp_file=stamp_file)
        if not second.get("skipped"):
            failures.append("24 小时内第二次调用应跳过")

        # 把时间戳往前拨一天，应该又能备
        with open(stamp_file, "w", encoding="utf-8") as handle:
            json.dump({"at": time.time() - 25 * 3600}, handle)
        third = backup.run(data_dir=data_dir, dest_dir=dest_dir, stamp_file=stamp_file)
        if third.get("skipped"):
            failures.append("超过 24 小时后应重新备份")
        if len(third.get("saved") or []) != 2:
            failures.append(f"第三次应备份两个文件，实际 {third.get('saved')}")

        forced = backup.run(force=True, data_dir=data_dir, dest_dir=dest_dir,
                            stamp_file=stamp_file)
        if forced.get("skipped"):
            failures.append("force=True 不许跳过")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"备份测试：{len(failures)} 项失败")
        return 1
    print("备份测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
