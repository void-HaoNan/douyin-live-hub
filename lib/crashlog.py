"""崩溃与未捕获异常的统一落盘。

三件事只在这里做，控制台和中台都调用 install()：
- faulthandler：段错误/访问冲突时把线程栈写下来（之前定位「线程里建 QPixmap」就是靠它）；
- sys.excepthook / threading.excepthook：普通未捕获异常也留一条，带时间和线程名；
- 轮转：文件超过阈值先挪成 .1，避免越写越大。

为什么要统一：以前控制台只开了 faulthandler、中台什么都没开，
崩了只能靠猜；现在两边一个入口，日志格式和位置都一致。
"""
from __future__ import annotations

import faulthandler
import os
import sys
import threading
import time
import traceback

_HANDLE = {"file": None}


def _rotate(path: str, limit_mb: float) -> None:
    try:
        if os.path.isfile(path) and os.path.getsize(path) > limit_mb * 1024 * 1024:
            old = path + ".1"
            if os.path.isfile(old):
                os.remove(old)
            os.replace(path, old)
    except OSError:
        pass


def install(name: str, path: str, limit_mb: float = 2.0) -> None:
    """给当前进程装好崩溃日志；失败也不影响主程序。"""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        _rotate(path, limit_mb)
        handle = open(path, "a", encoding="utf-8")
        _HANDLE["file"] = handle
        faulthandler.enable(handle)

        def excepthook(exc_type, exc, tb) -> None:
            try:
                handle.write("\n[%s] [%s] 未捕获异常\n"
                             % (time.strftime("%Y-%m-%d %H:%M:%S"), name))
                traceback.print_exception(exc_type, exc, tb, file=handle)
                handle.flush()
            except Exception:
                pass
            sys.__excepthook__(exc_type, exc, tb)

        def thread_hook(args) -> None:
            try:
                thread = getattr(args, "thread", None)
                handle.write("\n[%s] [%s] 线程未捕获异常 %s\n"
                             % (time.strftime("%Y-%m-%d %H:%M:%S"), name,
                                getattr(thread, "name", "?")))
                traceback.print_exception(args.exc_type, args.exc_value,
                                          args.exc_traceback, file=handle)
                handle.flush()
            except Exception:
                pass

        sys.excepthook = excepthook
        threading.excepthook = thread_hook
    except Exception:
        pass
