"""data 下追加大文件的滚动：到量滚一份 .old，只留一份，不删内容。

为什么要有：events.jsonl / chat_log.jsonl 是直播时一直追加的，一场直播几 MB，
长期不滚就是几十 MB；对话面板、好感度、点歌每次都要从里面读尾巴，越大越慢。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import log_rotate


def fill(path: str, size: int) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("x" * size)
        handle.write("\n")


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory(prefix="log_rotate_") as tmp:
        # 1) 没到门槛：一个字节都不动
        small = os.path.join(tmp, "small.jsonl")
        fill(small, 128)
        got = log_rotate.rotate(small, limit=1024)
        if got != 0 or not os.path.isfile(small) or os.path.exists(small + ".old"):
            failures.append(f"没到门槛不该滚：返回 {got}，原文件在={os.path.isfile(small)}")

        # 2) 到门槛：改名成 .old，内容一字不少，原文件消失
        big = os.path.join(tmp, "events.jsonl")
        fill(big, 2048)
        got = log_rotate.rotate(big, limit=1024)
        if got != 2049:
            failures.append(f"滚掉的字节数应为 2049，实际 {got}")
        if os.path.isfile(big):
            failures.append("滚完原文件应已改名，实际还在")
        if not os.path.isfile(big + ".old") or os.path.getsize(big + ".old") != 2049:
            failures.append("滚完应有一个同大小 .old")

        # 3) 再滚一次：只留一份 .old，旧的不再往后叠 .old.1
        fill(big, 4096)
        log_rotate.rotate(big, limit=1024)
        if os.path.getsize(big + ".old") != 4097:
            failures.append(".old 应被这一次覆盖，实际大小还是旧的")
        if os.path.exists(big + ".old.1"):
            failures.append("不该出现 .old.1：规则是只留一份旧文件")
        extra = [name for name in os.listdir(tmp) if name.startswith("events.jsonl")]
        if sorted(extra) != ["events.jsonl.old"]:
            failures.append(f"目录里应只剩 events.jsonl.old，实际 {extra}")

        # 4) 文件不存在：安静返回 0，不抛
        if log_rotate.rotate(os.path.join(tmp, "nope.jsonl")) != 0:
            failures.append("文件不存在时应返回 0")

        # 5) 别的进程正开着它（Windows 不允许改名）：这次放手，不当作失败
        if os.name == "nt":
            locked = os.path.join(tmp, "locked.jsonl")
            fill(locked, 2048)
            with open(locked, "r", encoding="utf-8"):
                got = log_rotate.rotate(locked, limit=1024)
            if got != 0:
                failures.append(f"文件被占用时应跳过（返回 0），实际 {got}")
            if not os.path.isfile(locked):
                failures.append("被占用时不能动原文件")

        # 6) 批量：只返回真正滚过的
        a = os.path.join(tmp, "a.jsonl")
        b = os.path.join(tmp, "b.jsonl")
        fill(a, 2048)
        fill(b, 16)
        done = log_rotate.rotate_all([a, b], limit=1024)
        if [os.path.basename(path) for path, _size in done] != ["a.jsonl"]:
            failures.append(f"批量滚动应只报 a.jsonl，实际 {done}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("滚动测试通过：没到量不动、到量滚一份、只留一份旧文件、被占用时放手")
    return 0


if __name__ == "__main__":
    sys.exit(main())
