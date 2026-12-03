"""lib/logtail 的测试：容错读日志（2026-11-12 现场是 gzip 魔数 0x8b 打崩对话框）。"""
from __future__ import annotations

import gzip
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import logtail


def main() -> int:
    failures: list[str] = []
    folder = tempfile.mkdtemp(prefix="logtail-")

    # 1) 普通文本：返回全文与新偏移
    path = os.path.join(folder, "a.log")
    with open(path, "wb") as handle:
        handle.write("第一行\n第二行\n".encode())
    text, offset = logtail.read_chunk(path, 0)
    if text.count("\n") != 2:
        failures.append(f"普通文本应读到 2 行，实际 {text!r}")
    if offset != os.path.getsize(path):
        failures.append(f"偏移应到文件尾，实际 {offset} != {os.path.getsize(path)}")

    # 2) 追加后从旧偏移续读：只拿到新增部分
    with open(path, "ab") as handle:
        handle.write("第三行\n".encode())
    text2, offset2 = logtail.read_chunk(path, offset)
    if "第三行" not in text2:
        failures.append(f"续读应含新增行，实际 {text2!r}")
    if offset2 != os.path.getsize(path):
        failures.append("续读后偏移没跟上文件尾")

    # 3) gzip 文件：不抛异常，返回空文本并跳过
    gz = os.path.join(folder, "b.log")
    with open(gz, "wb") as handle:
        handle.write(gzip.compress(b"binary junk"))
    text3, offset3 = logtail.read_chunk(gz, 0)
    if text3:
        failures.append(f"gzip 应被跳过，实际读到 {text3!r}")
    if offset3 != os.path.getsize(gz):
        failures.append("gzip 跳过后偏移应到文件尾，否则每轮都会重复撞")

    # 4) 混入非法 UTF-8 字节：用替换字符解码，不能抛
    bad = os.path.join(folder, "c.log")
    with open(bad, "wb") as handle:
        handle.write("正常".encode() + b"\x8b\xff")
    try:
        text4, _ = logtail.read_chunk(bad, 0)
        if "正常" not in text4:
            failures.append(f"坏字节前缀的正常文本应保留，实际 {text4!r}")
    except UnicodeDecodeError as error:
        failures.append(f"坏字节不该抛异常：{error}")

    # 5) 文件不存在：返回空，不抛
    try:
        text5, offset5 = logtail.read_chunk(os.path.join(folder, "missing.log"), 0)
        if text5 or offset5:
            failures.append("文件不存在应返回空文本和原偏移")
    except OSError as error:
        failures.append(f"文件不存在不该抛 OSError：{error}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"日志读取测试：{len(failures)} 项失败")
        return 1
    print("日志读取测试：全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
