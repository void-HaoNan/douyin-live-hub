"""网络小工具：端口探测的统一实现。

2026-11-07：项目里原来有六份 `port_open`，超时从 0.08 到 0.8 秒不等，行为不一致。
新代码一律用这里；老的按模块慢慢换（超时用参数保留原行为）。
"""
from __future__ import annotations

import socket


def port_open(port: int, timeout: float = 0.8) -> bool:
    """本地端口有没有在监听。连不上时最多等 timeout 秒。"""
    try:
        with socket.socket() as sock:
            sock.settimeout(timeout)
            return sock.connect_ex(("127.0.0.1", int(port))) == 0
    except OSError:
        return False
