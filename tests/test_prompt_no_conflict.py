"""提示词与工具能力不能互相矛盾。

规则出处：prompt_contract.py。这里只做两件事：
1. 插件里所有提示词字符串都不许出现「不要点歌」这类把已提供能力禁掉的措辞；
2. SILENT_TOKEN 必须只在 prompt_contract 里定义一次，提示词与拦截共用。

2026-11-13 之前踩过：代码给了点歌工具，提示词却写「不要点歌」。
"""
from __future__ import annotations

import ast
import importlib
import os
import pathlib
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PLUGIN_DIR = os.environ.get("DOUYIN_PLUGIN_DIR",
                            r"C:\Users\21903\data\plugins\astrbot_plugin_douyin_live")


def _docstring_nodes(tree: ast.AST) -> set[int]:
    """模块/类/函数的 docstring 节点 id：它们只是说明，不会发给模型。"""
    marks = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                marks.add(id(body[0].value))
    return marks


def _string_constants(tree: ast.AST) -> list[tuple[str, int]]:
    """收集会被拼进提示词的字符串常量；docstring 不算。"""
    skip = _docstring_nodes(tree)
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and id(node) not in skip:
            found.append((node.value, getattr(node, "lineno", 0)))
    return found


def main() -> int:
    failures = []

    contract_path = pathlib.Path(PLUGIN_DIR) / "prompt_contract.py"
    if not contract_path.is_file():
        failures.append("prompt_contract.py 不存在")
        contract = None
    else:
        sys.path.insert(0, str(PLUGIN_DIR))
        contract = importlib.import_module("prompt_contract")

    if contract is not None:
        for pattern in contract.FORBIDDEN_BAN_PATTERNS:
            for path in pathlib.Path(PLUGIN_DIR).glob("*.py"):
                if path.name in ("prompt_contract.py",):
                    continue
                tree = ast.parse(path.read_text(encoding="utf-8"))
                for text, line in _string_constants(tree):
                    if pattern in text:
                        failures.append(f"{path.name}:{line} 仍含禁令「{pattern}」")

        # SILENT_TOKEN 只许在契约文件里出现字面量
        occurrences = 0
        for path in pathlib.Path(PLUGIN_DIR).glob("*.py"):
            if path.name == "prompt_contract.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"))
            for text, _line in _string_constants(tree):
                if contract.SILENT_TOKEN in text:
                    occurrences += 1
        if occurrences:
            failures.append(f"SILENT_TOKEN 字面量在本体代码里还有 {occurrences} 处，应改用常量")

    if failures:
        print("✗ 提示词与能力冲突：")
        for item in failures:
            print("  -", item)
        return 1
    print("✓ 提示词与工具能力无冲突")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
