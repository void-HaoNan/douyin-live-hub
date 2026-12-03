"""薄壳启动器：exe 只做一件事——把包根目录加进 sys.path，然后跑 控制台.py。

为什么这么绕：界面代码（控制台.py、console_*.py、lib/*.py）以前被 PyInstaller
压进 exe 的 PYZ 里，改一行就得重新打包；而这些代码明明是明文更合适——
它们就在 exe 旁边，改完关掉重开就生效（三秒），跟以前源码版的热改体验一致。

约束：exe 里**不能**再带上同名模块，否则 PyInstaller 的 FrozenImporter 优先级高于
sys.path，会一直加载旧的那份、热改失效。build.py 里已经去掉了项目模块的收集，
只留 PySide6 运行时和标准库。
"""
from __future__ import annotations

import os
import sys
import time

BASE = ""


def _log(message: str) -> None:
    """启动过程写一行到 data/launcher.log：windowed 版没控制台，出问题只能靠它。"""
    try:
        folder = os.path.join(BASE, "data")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "launcher.log"), "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except OSError:
        pass


def _fatal(message: str) -> None:
    """windowed 模式没有控制台，错了只能弹个框，不然就是「双击没反应」。"""
    _log("FATAL " + message.replace("\n", " "))
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(None, message, "大肥鱼直播控制台", 0x10)
    except Exception:  # noqa: BLE001, S110 - 弹框失败就算了，别在启动器里再炸一次
        pass


def main() -> int:
    global BASE
    _log(f"启动器开始 frozen={bool(getattr(sys, 'frozen', False))} exe={sys.executable}")
    if getattr(sys, "frozen", False):
        BASE = os.path.dirname(os.path.abspath(sys.executable))
    else:
        BASE = os.path.dirname(os.path.abspath(__file__))
    _log("包根 = " + BASE)
    if BASE not in sys.path:
        sys.path.insert(0, BASE)
    try:
        os.chdir(BASE)
    except OSError as error:
        _log("切工作目录失败：" + str(error))
    entry = os.path.join(BASE, "控制台.py")
    if not os.path.isfile(entry):
        _fatal("找不到 控制台.py。\n\n请把整个目录一起拷贝，不要只拿 exe 出来。")
        return 2
    import importlib

    try:
        module = importlib.import_module("控制台")
        _log("控制台 模块已加载")
    except Exception as error:  # noqa: BLE001 - 启动失败要给人话，不能静默
        import traceback

        _log(f"import 失败：{error}\n{traceback.format_exc()}")
        _fatal(f"启动失败：{error}\n\n代码文件可能被改坏了，看看同目录下的 控制台.py。")
        return 1
    try:
        code = int(module.main() or 0)
        _log(f"main() 返回 {code}")
        return code
    except Exception as error:  # noqa: BLE001 - 主循环崩了也要留证据
        import traceback

        _log(f"main() 异常：{error}\n{traceback.format_exc()}")
        _fatal(f"运行出错：{error}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
