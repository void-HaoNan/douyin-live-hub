"""B站弹幕采集独立进程。

和 HTTP 中台解耦：中台重启（改代码、换配置、守护拉起来）不会把采集一起带走，
这段时间的弹幕照样写进 data/events.jsonl，中台起来后能补播。

单实例：命名互斥量 + pid 文件，重复启动只打印一行就退出。
"""
import os
import sys
import time

import json

import win32event
import win32api
import winerror

import bili_source
import config

HERE = os.path.dirname(os.path.abspath(__file__))
PID_FILE = os.path.join(HERE, "data", "bili_capture.pid")
MUTEX_NAME = "pymss_bili_capture"


def log(message: str) -> None:
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    print(line, flush=True)
    try:
        with open(os.path.join(HERE, "data", "bili_capture.log"), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def main() -> int:
    try:
        mutex = win32event.CreateMutex(None, False, MUTEX_NAME)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            print("B站采集已经在跑，本次不重复启动。")
            return 0
    except Exception:
        mutex = None

    try:
        win32api.SetConsoleTitleW("B站采集")
    except Exception:
        pass

    room = int(config.load().get("bilibili_room") or 0)
    if not room:
        print("没配置 bilibili_room，退出。")
        return 1

    source = bili_source.BiliSource(room, logger=log)
    source.start()
    log("B站采集已启动（房间 %s）" % room)
    try:
        with open(PID_FILE, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass

    try:
        while True:
            time.sleep(5)
            try:
                with open(os.path.join(HERE, "data", "bili_status.json"), "w", encoding="utf-8") as handle:
                    json.dump(source.status, handle, ensure_ascii=False)
            except OSError:
                pass
            if source._thread is None or not source._thread.is_alive():
                log("采集线程没了，重新拉起")
                source = bili_source.BiliSource(room, logger=log)
                source.start()
    except KeyboardInterrupt:
        log("收到中断，退出")
    finally:
        source.stop()
        try:
            os.remove(PID_FILE)
        except OSError:
            pass
        if mutex is not None:
            try:
                win32api.CloseHandle(mutex)
            except Exception:
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
