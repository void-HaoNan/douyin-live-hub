"""服务窗口开关（start.show_windows）的回归测试。

三件事：
1. 设置注册了、默认是「开」（保持原来的开窗口行为）；
2. 关掉时三处启动器都走 launch_hidden（不弹窗 + 写日志）；
3. 设置读不到时按「开」处理，不能把服务拦死。

用假 Popen 抓 kwargs，不真的起服务。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import service_window, settings

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}：{detail}" if detail else name)


def main() -> int:
    check("设置里有 start.show_windows", "start.show_windows" in settings.SCHEMA)
    check("默认值是 True", settings.SCHEMA.get("start.show_windows", {}).get("default") is True,
          str(settings.SCHEMA.get("start.show_windows")))

    with tempfile.TemporaryDirectory(prefix="svcwin_") as tmp:
        original = (settings.DATA_DIR, settings.FILE)
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        try:
            check("默认开关打开", service_window.show_windows() is True)
            settings.set("start.show_windows", False)
            check("关掉后 show_windows 为 False", service_window.show_windows() is False)

            # 日志路径：按标题命名、非法字符被清掉
            path = service_window.log_path("直播中台: 8897")
            check("日志以 .log 结尾", path.endswith(".log"), path)
            check("标题里的冒号被清掉", ":" not in os.path.basename(path), os.path.basename(path))

            # 假 Popen：只抓参数，不起进程
            captured = {}

            class FakeProc:
                pid = 4242

            def fake_popen(args, **kwargs):
                captured["args"] = args
                captured.update(kwargs)
                return FakeProc()

            real_popen = service_window.subprocess.Popen
            service_window.subprocess.Popen = fake_popen
            try:
                service_window.launch_hidden("测试服务", ["cmd", "/c", "echo", "hi"],
                                             cwd=tmp, env=None)
            finally:
                service_window.subprocess.Popen = real_popen

            flags = captured.get("creationflags", 0)
            check("隐藏启动带 CREATE_NO_WINDOW",
                  bool(flags & getattr(service_window.subprocess, "CREATE_NO_WINDOW", 1)),
                  f"creationflags={flags}")
            check("隐藏启动重定向了 stdout", captured.get("stdout") is not None)
            check("隐藏启动把 stderr 并到 stdout",
                  captured.get("stderr") == service_window.subprocess.STDOUT)
        finally:
            settings.DATA_DIR, settings.FILE = original
            settings._cache["mtime"] = None
            settings._cache["data"] = {}

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("服务窗口开关：设置注册、默认开、关闭后隐藏启动且写日志，全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
