"""更新回滚的回归测试。

2026-11-12：演练发现「回滚只还原被覆盖的文件，更新新增的文件永远留在盘上」，
回滚完等于半个新版本。修法是应用时把新增清单写到备份目录旁边，回滚时删掉。

这里不起真程序、不碰真包：把 update.HERE 指到临时目录，直接调 _restore。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import update


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="update-rollback-") as tmp:
        program = os.path.join(tmp, "app")
        os.makedirs(program)
        real_here = update.HERE
        update.HERE = program
        try:
            # 更新前：盘上只有 VERSION（旧内容）
            with open(os.path.join(program, "VERSION"), "w", encoding="utf-8") as handle:
                handle.write("1.5.2\n")

            # 备份目录：放旧 VERSION
            backup = os.path.join(program, "backups", "update-20260101-000000")
            os.makedirs(backup)
            with open(os.path.join(backup, "VERSION"), "w", encoding="utf-8") as handle:
                handle.write("1.5.1\n")

            # 更新时新增了一个文件，清单记在备份旁边
            added = os.path.join(program, "update_marker_152.py")
            with open(added, "w", encoding="utf-8") as handle:
                handle.write("UPDATED = True\n")
            with open(update._added_list_path(backup), "w", encoding="utf-8") as handle:
                json.dump(["update_marker_152.py"], handle, ensure_ascii=False)

            restored = update._restore(backup)

            with open(os.path.join(program, "VERSION"), encoding="utf-8") as handle:
                now = handle.read().strip()
            assert now == "1.5.1", f"版本没还原：{now}"
            assert not os.path.exists(added), "更新新增的文件没被删掉（就是这次修的 bug）"
            assert restored == 2, f"应还原 2 项（1 个文件 + 1 个删除），实际 {restored}"
            # 清单不能跟着还原进程序目录
            assert not os.path.exists(os.path.join(program, "_added.json")), "清单被拷进了程序目录"
        finally:
            update.HERE = real_here

    print("test_update_rollback OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
