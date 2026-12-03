"""打包清单：算清楚包里到底要放哪些文件。

以前 ``build.py`` 里是一份**手写的文件名清单**，已经烂过一次：漏了
``hub_handlers_*.py``、``hub_state.py``、``stardew_names.py``，打出来的包里
``import hub`` 直接 ModuleNotFoundError，而打包脚本仍然报「成功」。

现在反过来：**默认全部进包**，只排除构建工具本身，再对入口做一次 import 闭包，
把间接依赖补齐。界面代码也走这条路——exe 只是个薄壳启动器（见 launcher.py），
明文放在包里，改完关掉重开就生效。

只做静态分析（``ast``），不执行被分析的文件。
"""
from __future__ import annotations

import ast
import os
import sys

# 只排除构建/开发工具：它们不该出现在用户手里，也不参与运行。
EXCLUDE_MODULES = {
    "build.py",
    "launcher.py",
}

# 旧名字保留一下，别处还有引用
GUI_MODULES = EXCLUDE_MODULES

# 不在中台 import 闭包里、但运行时要用到的文件：
# - hub_supervisor.ps1：中台守护脚本
# - lib/emotes.py + data/emotes.json：AstrBot 插件按需 import（插件目录在仓库外，
#   静态分析扫不到）。漏掉的表现是「每条弹幕的表情代号静默变回原文」，日志里没痕迹。
EXTRA_FILES = ("hub_supervisor.ps1", "lib/emotes.py", "data/emotes.json")

# 服务进程自己也是 PySide6 程序，界面要读字体 / 图标 / 封面占位图
ASSET_DIRS = ("assets",)


def _existing(path: str) -> str | None:
    return path if os.path.isfile(path) else None


def _module_files(root: str, parts: list[str]) -> list[str]:
    """模块名 -> 项目里的候选文件。布局只有两种：根目录平铺 + ``lib`` 包。"""
    if not parts:
        return []
    found: list[str | None] = []
    if parts[0] == "lib":
        if len(parts) == 1:
            found.append(_existing(os.path.join(root, "lib", "__init__.py")))
        else:
            found.append(_existing(os.path.join(root, "lib", *parts[1:]) + ".py"))
            found.append(_existing(os.path.join(root, "lib", *parts[1:], "__init__.py")))
    elif len(parts) == 1:
        found.append(_existing(os.path.join(root, parts[0] + ".py")))
    return [item for item in found if item]


def imported_locals(root: str, path: str) -> list[str]:
    """一个文件里 import 到的**本地**模块（标准库和第三方自然落空）。"""
    try:
        with open(path, "r", encoding="utf-8") as handle:
            tree = ast.parse(handle.read(), filename=path)
    except (OSError, SyntaxError, UnicodeDecodeError):
        return []
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                hits += _module_files(root, alias.name.split("."))
        elif isinstance(node, ast.ImportFrom):
            if getattr(node, "level", 0):
                # 相对 import：按当前文件所在目录解析
                base = os.path.dirname(os.path.abspath(path))
                for alias in node.names:
                    candidate = _existing(os.path.join(base, alias.name + ".py"))
                    if candidate:
                        hits.append(candidate)
                continue
            module = (node.module or "").split(".") if node.module else []
            if module:
                hits += _module_files(root, module)
            for alias in node.names:
                if alias.name != "*":
                    hits += _module_files(root, module + [alias.name])
    return hits


def entry_scripts(root: str) -> list[str]:
    """默认入包：根目录所有 .py，去掉控制台界面自己的模块。"""
    names = sorted(name for name in os.listdir(root) if name.endswith(".py"))
    return [os.path.join(root, name) for name in names if name not in GUI_MODULES]


def service_files(root: str) -> list[str]:
    """返回包里要放的文件，相对项目根、正斜杠分隔、已排序。"""
    seen: dict[str, None] = {}
    queue = entry_scripts(root)
    while queue:
        path = queue.pop()
        rel = os.path.relpath(path, root).replace("\\", "/")
        if rel in seen:
            continue
        seen[rel] = None
        queue.extend(imported_locals(root, path))
    seen["lib/__init__.py"] = None
    for name in EXTRA_FILES:
        if os.path.isfile(os.path.join(root, name)):
            seen[name] = None
    missing = [rel for rel in seen if not os.path.isfile(os.path.join(root, rel))]
    for rel in missing:
        seen.pop(rel)
    return sorted(seen)


def stdlib_imports(root: str) -> list[str]:
    """扫出包里代码用到的标准库模块（含子模块名），给 PyInstaller 当 hidden-import。

    薄壳 exe 自己只 import 了 os/sys/time，PyInstaller 静态分析看不到项目代码，
    于是 ``urllib.request`` 这种子模块会被漏掉，运行时直接
    ``ModuleNotFoundError: No module named 'urllib.request'``（实测崩在控制台第 13 行）。

    只收标准库：第三方（aiohttp、numpy、sherpa）由服务用自己的 Python 加载，不该进 exe。
    """
    names: set[str] = set()
    for rel in service_files(root):
        if not rel.endswith(".py"):
            continue
        path = os.path.join(root, rel)
        try:
            with open(path, encoding="utf-8") as handle:
                tree = ast.parse(handle.read(), filename=path)
        except (OSError, SyntaxError, UnicodeDecodeError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    names.add(alias.name)
            elif isinstance(node, ast.ImportFrom):
                if getattr(node, "level", 0) or not node.module:
                    continue
                names.add(node.module)
    return sorted(name for name in names
                  if name.split(".")[0] in sys.stdlib_module_names)
