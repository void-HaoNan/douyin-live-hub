"""统一日志：和 AstrBot 一样分级、带时间、彩色控制台、文件滚动。

用法：
    from logger import get_logger
    log = get_logger("hub")
    log.info("启动")
    log.warning("显存不足")
    log.error("取歌失败")
"""

from __future__ import annotations

import logging
import os
import sys
import time

from lib import apppaths

RESET = "\033[0m"
COLORS = {
    "DEBUG": "\033[90m",
    "INFO": "\033[36m",
    "WARNING": "\033[33m",
    "ERROR": "\033[31m",
    "CRITICAL": "\033[1;31m",
}

LOG_DIR = os.path.join(apppaths.app_dir(), "data")
LOG_FILE = os.path.join(LOG_DIR, "runtime.log")
MAX_BYTES = 5 * 1024 * 1024


def _enable_color() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


class ColorFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(record.created))
        level = record.levelname
        color = COLORS.get(level, "")
        return f"{stamp} [{color}{level}{RESET}] [{record.name}] {record.getMessage()}"


def _rotate(path: str) -> None:
    try:
        if os.path.isfile(path) and os.path.getsize(path) > MAX_BYTES:
            os.replace(path, path + ".1")
    except Exception:
        pass


def get_logger(name: str) -> logging.Logger:
    logger = logging.getLogger(f"pymss.{name}")
    if logger.handlers:
        return logger
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    os.makedirs(LOG_DIR, exist_ok=True)
    _rotate(LOG_FILE)

    stream = logging.StreamHandler(sys.stdout)
    stream.setFormatter(ColorFormatter())
    stream.setLevel(logging.DEBUG)
    logger.addHandler(stream)

    file_handler = logging.FileHandler(LOG_FILE, encoding="utf-8")
    file_handler.setFormatter(logging.Formatter(
        "%(asctime)s [%(levelname)s] [%(name)s] %(message)s", "%Y-%m-%d %H:%M:%S"))
    file_handler.setLevel(logging.INFO)
    logger.addHandler(file_handler)
    _enable_color()
    return logger
