"""回归：`queue_svc.py` 不再自带 HTTP 入口（旧 `Handler` 已删）。

删它的原因：1.1.90 把 `/submit` 路由和它的处理函数都删了，但 `queue_svc.py` 末尾那个
备用 http.server 里还留着一条 `startswith("/submit")` 分支，直接调 `submit()`
——那是最后一条能绕过 song_limits 闸子的排歌路径。同一个入口还带了 `/progress /history
/volume /pause /resume /skip` 的重复实现，路由早就在 hub.py 注册过一份。

这条测试用语法树判断（不看注释），确认：
1. 没有 `class Handler`；
2. 没有 `import http.server`；
3. 代码里不再出现 `"/submit"` 字符串；
4. 模块仍然能被导入（里面没有顺手起服务的副作用）。
"""
import ast
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

TARGET = os.path.join(ROOT, "queue_svc.py")


def main() -> int:
    failures = []
    with open(TARGET, encoding="utf-8") as handle:
        text = handle.read()
    tree = ast.parse(text)

    class_names = [node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)]
    if "Handler" in class_names:
        failures.append("queue_svc.py 里还有 class Handler（旧 http.server 入口）")

    http_imports = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            http_imports.extend(alias.name for alias in node.names if alias.name == "http.server")
        if isinstance(node, ast.ImportFrom) and node.module == "http.server":
            http_imports.append("from http.server")
    if http_imports:
        failures.append(f"queue_svc.py 还在 import {http_imports}")

    submit_literals = [node.value for node in ast.walk(tree)
                       if isinstance(node, ast.Constant) and node.value == "/submit"]
    if submit_literals:
        failures.append("代码里还有 '/submit' 分支")

    base_handler_refs = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id == "BaseHTTPRequestHandler":
            base_handler_refs.append(node.lineno)
        if isinstance(node, ast.Attribute) and node.attr == "ThreadingHTTPServer":
            base_handler_refs.append(node.lineno)
    if base_handler_refs:
        failures.append(f"还有 http.server 相关引用，行：{base_handler_refs}")

    try:
        import queue_svc  # noqa: F401 - 只为验证导入没有副作用
    except Exception as error:  # noqa: BLE001 - 导入失败就是这次改造的锅
        failures.append(f"导入 queue_svc 失败：{type(error).__name__}: {error}")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS queue_svc 没有独立 HTTP 入口，/submit 旁路已删，模块可导入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
