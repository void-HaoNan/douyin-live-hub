"""播放器悬浮窗跟随控制台的参数解析与主题注册测试（离屏，不显示真实窗口）。"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

import player_float


def check_theme_process_registration() -> list[str]:
    """PlayerFloat 启动时要登记当前 PID：这样主题广播不会把它当无关进程过滤掉。

    离屏造一个窗口，只验证注册调用；位置恢复、写 PID、刷新和轮询线程全部换掉，
    不读真实 float_*.json，也不发任何 HTTP。
    """
    failures: list[str] = []
    from lib import theme_bus

    app = QApplication.instance() or QApplication([])
    calls: list[int] = []
    saved_register = theme_bus.register_process
    methods = ("_restore_geometry", "_mark_alive", "_save_geometry", "refresh", "_poll_loop")
    saved_methods = {name: getattr(player_float.PlayerFloat, name) for name in methods}
    from lib import win_top

    saved_topmost = win_top.set_topmost
    window = None
    try:
        def fake_register(pid=None):
            value = os.getpid() if pid is None else int(pid)
            calls.append(value)
            return value

        theme_bus.register_process = fake_register
        for name in methods:
            setattr(player_float.PlayerFloat, name, lambda self, *args, **kwargs: None)
        win_top.set_topmost = lambda *args, **kwargs: None
        window = player_float.PlayerFloat()
        if not calls:
            failures.append("PlayerFloat 启动时没有调用 theme_bus.register_process()")
        elif calls != [os.getpid()]:
            failures.append(f"主题广播应只登记当前 PID {os.getpid()}，实际 {calls}")
        if window.timer.interval() != 1000 or not window.timer.isActive():
            failures.append("播放器 1 秒轮询兜底被破坏")
    except Exception as error:  # noqa: BLE001 - 测试要报出是哪一步崩了
        failures.append(f"播放器注册检查抛异常：{type(error).__name__}: {error}")
    finally:
        theme_bus.register_process = saved_register
        for name, value in saved_methods.items():
            setattr(player_float.PlayerFloat, name, value)
        win_top.set_topmost = saved_topmost
        if window is not None:
            window.deleteLater()
        app.processEvents()
    return failures


def main() -> int:
    failures = []
    old = list(sys.argv)
    try:
        sys.argv = ["player_float.py", "--parent", "12345"]
        if player_float._parent_pid() != 12345:
            failures.append("--parent 12345 没解析出来")

        sys.argv = ["player_float.py"]
        if player_float._parent_pid() != 0:
            failures.append("不带参数时应为 0（手动启动不跟随）")

        sys.argv = ["player_float.py", "--parent", "abc"]
        if player_float._parent_pid() != 0:
            failures.append("非数字参数应回退成 0，不能抛错")

        sys.argv = ["player_float.py", "--parent"]
        if player_float._parent_pid() != 0:
            failures.append("--parent 后面没值时回退成 0")
    finally:
        sys.argv = old

    failures.extend(check_theme_process_registration())

    # 主题/外观/字体都走 lib.theme，而且要动态读，不能在导入时定死。
    from lib import float_style, theme

    originals = {
        "palette": float_style.palette,
        "resolve": theme.resolve,
        "appearance": theme.appearance,
        "font_name": theme.font_name,
        "accent": theme.accent,
    }
    seen = []
    try:
        float_style.palette = lambda mode, appearance=None: (
            seen.append((mode, appearance)) or
            {"fg": (240, 240, 240), "meta": (200, 200, 200),
             "dim": (160, 160, 160), "head": (210, 210, 210),
             "track": (60, 60, 60), "line": (80, 80, 80),
             "card_bg": (30, 30, 30, 255), "border": (70, 70, 70)})
        theme.appearance = lambda: "system"
        theme.resolve = lambda mode=None: "dark"
        theme.font_name = lambda: "ThemeFace"
        theme.accent = lambda: "#abcdef"
        colors = player_float.float_palette("card")
        if seen[-1] != ("card", "dark"):
            failures.append(f"浮动窗色板没有把实际外观传下去：{seen[-1]}")
        if colors.get("card_bg") != (30, 30, 30, 255):
            failures.append(f"浮动窗色板没有使用 float_style.palette：{colors}")
        if player_float._appearance() != "dark":
            failures.append("浮动窗没有把 system 解析成实际深浅色")
        if player_float._font_family() != "ThemeFace":
            failures.append(f"浮动窗字体没有动态读主题：{player_float._font_family()}")
        if player_float.accent_color() != "#abcdef":
            failures.append(f"浮动窗强调色没有动态读主题：{player_float.accent_color()}")
    finally:
        float_style.palette = originals["palette"]
        theme.resolve = originals["resolve"]
        theme.appearance = originals["appearance"]
        theme.font_name = originals["font_name"]
        theme.accent = originals["accent"]

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"悬浮窗跟随测试：{len(failures)} 项失败")
        return 1
    print("悬浮窗跟随测试：参数跟随 / 主题外观 / 字体与强调色动态读取 / 主题广播注册 全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
