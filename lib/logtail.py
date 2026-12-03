"""读日志尾部的一小块：二进制读 + 容错解码 + 跳过压缩文件（2026-11-12）。

现象：`对话面板.py:675 _read_log` 抛 `UnicodeDecodeError: 'utf-8' codec can't decode byte 0x8b`，
崩溃日志里累计 8239 次。0x8b 是 gzip 魔数的第二个字节——面板按 UTF-8 文本读了一个压缩/二进制文件。

顺带修掉一个隐性错位：以前用文本模式 `open(..., "r")` 再 `seek(offset)` / `tell()`，
而 offset 来自 `os.path.getsize`（字节数）；文本模式的 tell() 返回的是不透明 cookie，
两者混用会让断点偏移，读出来的行可能从半个字符开始。统一用二进制读就对齐了。
"""
from __future__ import annotations

GZIP_MAGIC = b"\x1f\x8b"


def read_chunk(path: str, offset: int) -> tuple[str, int]:
    """从 offset 读到文件尾，返回 (文本, 新偏移)。

    - 文件读不到：返回 ("", offset)，调用方自己决定要不要重试；
    - 读到压缩文件（gzip 魔数）：返回 ("", 文件大小)，并**跳过**这段，避免每轮都撞；
    - 非 UTF-8 字节：用 replace 解码，不再抛异常打断整个面板。
    """
    try:
        with open(path, "rb") as handle:
            handle.seek(max(0, int(offset)))
            raw = handle.read()
            new_offset = handle.tell()
    except OSError:
        return "", offset

    if raw[:2] == GZIP_MAGIC:
        return "", new_offset
    if not raw:
        return "", new_offset
    return raw.decode("utf-8", "replace"), new_offset
