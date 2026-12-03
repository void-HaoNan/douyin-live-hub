"""抖音弹幕采集独立进程（和 B站 采集同一套模板）。

和 HTTP 中台解耦：中台重启（改代码、换配置、被守护拉起）不会把采集一起带走，
这段时间的弹幕照样写进 data/events.jsonl，中台起来后从断点续读、补播。

生命周期（两套采集一致，见 capture_supervisor.py）：
1. 抢命名互斥量，已经是第二个就打印一行退出；
2. **先把 pid 和状态写出来**，再去起采集——以前写在阻塞循环之后，正常直播永远
   执行不到，守护/中台都以为它没起来，于是又拉一个，两条采集连同一房间，
   每条弹幕进来两遍（2026-11-08 现场）；
3. 后台线程每 5 秒刷新状态文件（守护靠它的修改时间判有没有卡死）；
4. 采集对象没了就原地重拉，进程被守护杀掉就由守护重新拉起。
"""
import json
import os
import sys
import threading
import time

import win32api
import win32event
import winerror

import capture_ws

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
PID_FILE = os.path.join(DATA, "douyin_capture.pid")
STATUS_FILE = os.path.join(DATA, "douyin_status.json")
MUTEX_NAME = "pymss_douyin_capture"
HEARTBEAT_SECONDS = 5


def _line_count() -> int:
    path = os.path.join(DATA, "events.jsonl")
    try:
        with open(path, "rb") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return 0


def log(message: str) -> None:
    line = "%s %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message)
    print(line, flush=True)
    try:
        with open(os.path.join(DATA, "douyin_capture.log"), "a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def _write_pid() -> None:
    try:
        os.makedirs(DATA, exist_ok=True)
        with open(PID_FILE, "w", encoding="utf-8") as handle:
            handle.write(str(os.getpid()))
    except OSError:
        pass


def _write_status(messages: int) -> None:
    health = capture_ws.health()
    try:
        with open(STATUS_FILE, "w", encoding="utf-8") as handle:
            json.dump({"pid": os.getpid(), "alive": True,
                       "messages": messages, "at": time.time(),
                       "connected": bool(health.get("connected")),
                       "phase": str(health.get("phase") or ""),
                       "last_error": str(health.get("last_error") or ""),
                       "last_event_at": float(health.get("last_event_at") or 0.0),
                       "last_open_at": float(health.get("last_open_at") or 0.0),
                       "cookie_fields": int(health.get("cookie_fields") or 0)},
                      handle, ensure_ascii=False)
    except OSError:
        pass


def _status_loop() -> None:
    """每 5 秒写一次状态：守护按这个文件的修改时间判采集有没有卡死。"""
    while True:
        _write_status(_line_count())
        time.sleep(HEARTBEAT_SECONDS)


def main() -> int:
    try:
        mutex = win32event.CreateMutex(None, False, MUTEX_NAME)
        if win32api.GetLastError() == winerror.ERROR_ALREADY_EXISTS:
            print("抖音采集已经在跑，本次不重复启动。")
            return 0
    except Exception:  # noqa: BLE001 - 没有互斥量也要能跑
        mutex = None

    try:
        win32api.SetConsoleTitleW("抖音采集")
    except Exception:  # noqa: BLE001 - 改标题失败不影响采集
        pass

    os.makedirs(DATA, exist_ok=True)

    # 先落 pid 和第一份状态，再去起采集：顺序反了就永远写不出来
    _write_pid()
    _write_status(_line_count())
    log("抖音采集已启动")
    threading.Thread(target=_status_loop, name="capture-status", daemon=True).start()

    try:
        while True:
            if getattr(capture_ws, "_FETCHER", None) is None:
                try:
                    capture_ws.main(use_lock=False)
                except Exception as error:  # noqa: BLE001 - 采集挂了要重来，不能整个进程退
                    log(f"抖音采集启动失败：{error}")
            time.sleep(10)
    except KeyboardInterrupt:
        log("收到中断，退出")
    finally:
        try:
            capture_ws.stop()
        except Exception:  # noqa: BLE001 - 收尾失败不影响退出
            pass
        try:
            os.remove(PID_FILE)
        except OSError:
            pass
        if mutex is not None:
            try:
                win32api.CloseHandle(mutex)
            except Exception:  # noqa: BLE001 - 关句柄失败无所谓
                pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
