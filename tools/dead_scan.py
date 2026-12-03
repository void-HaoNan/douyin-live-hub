"""死代码扫描：仓库里定义了、但全库没人引用的模块级函数/类/常量。

只做候选发现，默认不动文件；`--apply` 会按 AST 逐个删（含装饰器），删完请重扫，
直到没有新叶子——「只被已删函数调用」的根要第二轮才挖出来。

不扫：vendor / runtime / _vendor / _deps / docs / _tts_compare / __pycache__（第三方与本机缓存）。

用法：
    python tools/dead_scan.py           # 列候选
    python tools/dead_scan.py --apply   # 删掉候选，反复扫到收敛（最多 10 轮）
"""
from __future__ import annotations

import ast
import os
import pathlib
import re
import sys
from collections import Counter

ROOT = pathlib.Path(__file__).resolve().parent.parent
PLUGIN = pathlib.Path(os.environ.get("PYMSS_PLUGIN", ""))  # 用环境变量指定；空就只扫仓库
SKIP_DIRS = {"tools", "vendor", "runtime", "_vendor", "_deps", "assets", "models",
             "docs", "dist-update", "dist-portable", "__pycache__", "_tts_compare"}
#: 框架按名字调用的入口，别当死代码
WHITELIST = {"main", "run", "setup", "teardown"}
WORD = re.compile(r"[A-Za-z_\u4e00-\u9fff][A-Za-z0-9_\u4e00-\u9fff]*")


def repo_files() -> list:
    out = []
    for path in ROOT.rglob("*.py"):
        rel = path.relative_to(ROOT)
        if any(part in SKIP_DIRS for part in rel.parts):
            continue
        if path.name.startswith(("test_", "stress_")):
            continue
        out.append(path)
    return out


def definitions(path: pathlib.Path, tree) -> list:
    found = []
    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.append((node.name, node))
        elif isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id.isupper() and len(target.id) > 3:
                    found.append((target.id, node))
    return found


def scan(files: list) -> dict:
    counter: Counter = Counter()
    sources = list(files) + sorted(PLUGIN.glob("*.py"))
    sources += [p for p in (ROOT / "tests").glob("*.py")]
    for path in sources:
        try:
            counter.update(WORD.findall(path.read_text(encoding="utf-8")))
        except UnicodeDecodeError:
            continue
    dead = {}
    for path in files:
        try:
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        except (SyntaxError, UnicodeDecodeError):
            continue
        for name, node in definitions(path, tree):
            if name in WHITELIST or name.startswith("__"):
                continue
            if counter[name] <= 1:
                dead.setdefault(path, []).append((name, node))
    return dead


def drop(path: pathlib.Path, items: list) -> None:
    text = path.read_text(encoding="utf-8-sig")
    lines = text.splitlines()
    for _name, node in sorted(items, key=lambda item: item[1].lineno, reverse=True):
        end = node.end_lineno
        while end < len(lines) and not lines[end].strip():
            end += 1
        del lines[node.lineno - 1:end]
    new_text = "\n".join(lines) + "\n"
    ast.parse(new_text)
    path.write_text(new_text, encoding="utf-8", newline="\n")
    print(f"  {path.relative_to(ROOT)}：删 {', '.join(name for name, _ in items)}")


def main() -> int:
    apply = "--apply" in sys.argv
    files = repo_files()
    rounds = 10 if apply else 1
    for round_no in range(1, rounds + 1):
        dead = scan(files)
        if not dead:
            print(f"第 {round_no} 轮：没有候选，收敛")
            return 0
        total = sum(len(items) for items in dead.values())
        print(f"第 {round_no} 轮：{total} 个候选")
        for path, items in dead.items():
            for name, node in items:
                print(f"  {path.relative_to(ROOT)}:{node.lineno}  {name}")
            if apply:
                drop(path, items)
        if not apply:
            print("\n只列候选（加 --apply 才会删）")
            return 0
    print("到 10 轮还没收敛，停下来人工看")
    return 1


if __name__ == "__main__":
    sys.exit(main())
