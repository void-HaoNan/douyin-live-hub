"""主题广播测试：WM_APP 消息解析、PID 过滤、register_process 与 reason。

广播只针对假的窗口/PID，不碰真实窗口；不修改系统主题注册表。
运行：python -X utf8 tests/test_theme_bus.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from lib import theme_bus


def check_constants() -> list[str]:
    failures = []
    if theme_bus.WM_THEME < 0x8000:
        failures.append("WM_THEME 必须落在 WM_APP 之后的私有消息区间")
    if theme_bus.WM_THEME == 0x8000:
        failures.append("WM_THEME 不能正好等于 WM_APP，免得和系统/其它库撞车")
    if theme_bus.REASON_APP != "app" or theme_bus.REASON_SYSTEM != "system":
        failures.append("reason 只认 app / system")
    if theme_bus.REASON_APP_CODE == theme_bus.REASON_SYSTEM_CODE:
        failures.append("应用广播和系统广播的 wParam 不能相同")
    return failures


def check_message_parse() -> list[str]:
    failures = []
    if theme_bus.message_id(0) != 0:
        failures.append("空指针应解析成 0")
    if theme_bus.is_theme_message(0):
        failures.append("空指针不该被当成主题消息")
    msg = wt.MSG()
    msg.message = theme_bus.WM_THEME
    msg.wParam = theme_bus.REASON_SYSTEM_CODE
    ptr = ctypes.cast(ctypes.byref(msg), ctypes.c_void_p).value
    if theme_bus.message_id(ptr) != theme_bus.WM_THEME:
        failures.append(f"应解析出 {theme_bus.WM_THEME}，实际 {theme_bus.message_id(ptr)}")
    if not theme_bus.is_theme_message(ptr):
        failures.append("is_theme_message 没认出主题消息")
    if theme_bus.message_reason(ptr) != "system":
        failures.append(f"系统广播 reason 应解析成 system，实际 {theme_bus.message_reason(ptr)!r}")
    msg.wParam = theme_bus.REASON_APP_CODE
    if theme_bus.message_reason(ptr) != "app":
        failures.append("应用广播 reason 应解析成 app")
    if theme_bus.message_reason(0) != "":
        failures.append("空指针 reason 应为空串")
    msg.message = 0x0010  # WM_CLOSE
    if theme_bus.is_theme_message(ptr):
        failures.append("别的消息不该被当成主题消息")
    return failures


def check_registration() -> list[str]:
    failures = []
    saved = set(theme_bus.registered_processes())
    try:
        theme_bus.clear_registered_processes()
        if theme_bus.register_process(4321) != 4321:
            failures.append("register_process 应返回注册的 PID")
        if 4321 not in theme_bus.registered_processes():
            failures.append("register_process 后 PID 不在注册表")
        if not theme_bus.process_allowed(4321):
            failures.append("已注册 PID 应被允许")
        if theme_bus.process_allowed(987654):
            failures.append("未注册且不存在的 PID 不应被允许")
        if theme_bus.register_process(0) != 0 or theme_bus.register_process(-1) != -1:
            failures.append("register_process 对非法 PID 应原样返回且不崩溃")
        if theme_bus.process_allowed(0) or theme_bus.process_allowed(-1):
            failures.append("非法 PID 不应被允许")
        if not theme_bus.unregister_process(4321):
            failures.append("unregister_process 应返回 True")
        if 4321 in theme_bus.registered_processes():
            failures.append("unregister_process 后 PID 还在注册表")
        theme_bus.register_process()
        if os.getpid() not in theme_bus.registered_processes():
            failures.append("register_process() 默认应注册当前进程")
    finally:
        theme_bus.clear_registered_processes()
        for pid in saved:
            theme_bus.register_process(pid)
    return failures


def check_broadcast_pid_filter() -> list[str]:
    failures = []
    saved = {
        "qt_windows": theme_bus.qt_windows,
        "window_pid": theme_bus.window_pid,
        "_post": theme_bus._post,
    }
    registered = set(theme_bus.registered_processes())
    posted: list[tuple[int, int]] = []
    try:
        theme_bus.clear_registered_processes()
        theme_bus.register_process(1111)
        theme_bus.register_process(3333)
        theme_bus.qt_windows = lambda: [
            (101, "控制台"), (202, "OBS"), (303, "播放器悬浮"), (404, "坏窗口")]
        pid_map = {101: 1111, 202: 2222, 303: 3333, 404: 0}

        def fake_pid(hwnd):
            if hwnd == 404:
                raise OSError("模拟窗口已销毁")
            return pid_map.get(hwnd, 0)

        theme_bus.window_pid = fake_pid

        def fake_post(hwnd, reason_code):
            posted.append((hwnd, reason_code))
            return True

        theme_bus._post = fake_post
        sent = theme_bus.broadcast(reason="system")
        if sent != 2:
            failures.append(f"应只发给 2 个已注册 PID 的窗口，实际 {sent}")
        if [hwnd for hwnd, _code in posted] != [101, 303]:
            failures.append(f"广播发给了不该发的窗口：{posted}")
        if any(code != theme_bus.REASON_SYSTEM_CODE for _hwnd, code in posted):
            failures.append("系统广播的 reason 没有写进 wParam")

        posted.clear()
        sent = theme_bus.broadcast()
        if sent != 2 or any(code != theme_bus.REASON_APP_CODE for _hwnd, code in posted):
            failures.append("默认广播不是 app reason")

        posted.clear()
        sent = theme_bus.broadcast(reason="bogus")
        if sent != 2 or any(code != theme_bus.REASON_APP_CODE for _hwnd, code in posted):
            failures.append("非法 reason 应安全回退 app")

        posted.clear()
        sent = theme_bus.broadcast(reason="system", pids=[3333])
        if sent != 1 or [hwnd for hwnd, _code in posted] != [303]:
            failures.append(f"显式 pids 过滤不对：{posted}")

        # 枚举失败不允许抛异常
        theme_bus.qt_windows = lambda: (_ for _ in ()).throw(OSError("枚举失败"))
        if theme_bus.broadcast() != 0:
            failures.append("枚举失败时应返回 0")
    finally:
        theme_bus.qt_windows = saved["qt_windows"]
        theme_bus.window_pid = saved["window_pid"]
        theme_bus._post = saved["_post"]
        theme_bus.clear_registered_processes()
        for pid in registered:
            theme_bus.register_process(pid)
    return failures


def check_window_pid_safe() -> list[str]:
    failures = []
    try:
        if theme_bus.window_pid(0) != 0:
            failures.append("window_pid(0) 应为 0")
        if theme_bus.window_pid(0xDEADBEEF) != 0:
            failures.append("无效 HWND 的 PID 应为 0")
    except Exception as error:  # noqa: BLE001
        failures.append(f"window_pid 对无效句柄不应抛异常：{error}")
    return failures


def check_system_reader() -> list[str]:
    failures = []
    value = theme_bus.read_system_dark()
    if not isinstance(value, bool):
        failures.append("theme_bus.read_system_dark 应返回 bool")
    return failures


def main() -> int:
    failures = []
    for check in (check_constants, check_message_parse, check_registration,
                  check_broadcast_pid_filter, check_window_pid_safe, check_system_reader):
        try:
            failures += check()
        except Exception as error:  # noqa: BLE001 - 测试自身要报出具体哪一项崩了
            failures.append(f"{check.__name__} 抛异常：{type(error).__name__}: {error}")
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("主题广播测试通过：消息/reason 解析、PID 过滤、注册与系统色读取")
    return 0


if __name__ == "__main__":
    sys.exit(main())
