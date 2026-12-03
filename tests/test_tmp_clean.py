"""data/tmp 过期临时文件的清理：按年龄删、按总量删、缓存目录与刚写的文件不碰。

为什么要有：RVC / gradio 每合成一次就在 data/tmp 留一个中间 wav，一个几十 MB，
实测一天攒了 423 MB，不清理就跟着包一起搬来搬去。
"""

from __future__ import annotations

import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import tmp_clean


def put(path: str, size: int, when: float) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write("x" * size)
    os.utime(path, (when, when))


def main() -> int:
    failures = []
    now = 1_800_000_000.0
    day = 24 * 60 * 60
    with tempfile.TemporaryDirectory(prefix="tmp_clean_") as tmp:
        # 1) 过期的删掉，新的留着
        put(os.path.join(tmp, "old.wav"), 1024, now - 3 * day)
        put(os.path.join(tmp, "mid.wav"), 2048, now - 2 * day)
        put(os.path.join(tmp, "fresh.wav"), 4096, now - 60)
        removed, freed = tmp_clean.clean(tmp, now=now)
        if removed != 2 or freed != 3072:
            failures.append(f"应删 2 个共 3072 字节，实际 {removed} 个 {freed} 字节")
        left = sorted(os.listdir(tmp))
        if left != ["fresh.wav"]:
            failures.append(f"只该留 fresh.wav，实际 {left}")

    with tempfile.TemporaryDirectory(prefix="tmp_clean_") as tmp:
        # 2) 缓存目录整个不动（删了要重新下 90 MB）
        put(os.path.join(tmp, "fastembed_cache", "model_optimized.onnx"), 4096, now - 30 * day)
        put(os.path.join(tmp, "gradio", "tmpabc.wav"), 1024, now - 30 * day)
        removed, _ = tmp_clean.clean(tmp, now=now)
        if removed != 1:
            failures.append(f"只该删 gradio 里那个，实际删了 {removed} 个")
        if not os.path.isfile(os.path.join(tmp, "fastembed_cache", "model_optimized.onnx")):
            failures.append("fastembed_cache 不该被删")

    with tempfile.TemporaryDirectory(prefix="tmp_clean_") as tmp:
        # 3) 年龄都没过，但总量超了：从最老的删到不超
        for index in range(5):
            put(os.path.join(tmp, f"f{index}.wav"), 1024, now - 2 * day + index)
        removed, freed = tmp_clean.clean(tmp, max_age_seconds=10 * day, limit_bytes=3 * 1024, now=now)
        if removed != 2 or freed != 2048:
            failures.append(f"超量应从最老的删 2 个共 2048 字节，实际 {removed} 个 {freed} 字节")
        if sorted(os.listdir(tmp)) != ["f2.wav", "f3.wav", "f4.wav"]:
            failures.append(f"留下最新的 3 个，实际 {sorted(os.listdir(tmp))}")

    with tempfile.TemporaryDirectory(prefix="tmp_clean_") as tmp:
        # 4) 一小时内的文件就算超量也不删（可能正被合成进程读）
        put(os.path.join(tmp, "busy.wav"), 8 * 1024, now - 600)
        put(os.path.join(tmp, "older.wav"), 8 * 1024, now - 600)
        removed, _ = tmp_clean.clean(tmp, max_age_seconds=10 * day, limit_bytes=1024, now=now)
        if removed != 0:
            failures.append(f"刚写过的文件不该删，实际删了 {removed} 个")
        if len(os.listdir(tmp)) != 2:
            failures.append("1 小时内的文件必须都留着")

    # 5) 目录不存在：安静返回 0
    if tmp_clean.clean(os.path.join(tempfile.gettempdir(), "no_such_tmp_dir_1193")) != (0, 0):
        failures.append("目录不存在时应返回 (0, 0)")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("临时目录清理测试通过：按年龄删、缓存不动、超量从老删、新文件不碰")
    return 0


if __name__ == "__main__":
    sys.exit(main())
