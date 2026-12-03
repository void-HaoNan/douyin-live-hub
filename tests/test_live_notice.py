"""开播勾选弹窗与 @全体 的回归测试。

覆盖 2026-11-08 修的两个坑：
1. 勾选弹窗返回的是路径字符串，原来直接 `for name, path in chosen` 会拆包崩溃；
2. 「@全体成员」只是占位值，不能漏进要启动的程序列表里。
"""
import importlib.util
import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def load_console():
    path = os.path.join(ROOT, "控制台.py")
    spec = importlib.util.spec_from_file_location("console_notice_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["console_notice_under_test"] = module
    spec.loader.exec_module(module)
    return module


def main() -> int:
    module = load_console()
    console = module.Console
    payload = module.ATALL_PAYLOAD
    targets = [("抖音直播伴侣", r"C:\apps\douyin.exe"), ("OBS", r"C:\apps\obs64.exe")]
    failures = []

    # 1) 全选：两个程序 + @全体
    stub = SimpleNamespace(_pick_items=lambda title, items: [item[1] for item in items])
    picked, atall = console._pick_launch_targets(stub, targets)
    if picked != targets:
        failures.append(f"全选时程序列表不对：{picked}")
    if atall is not True:
        failures.append(f"全选时 atall 应为 True，实际 {atall!r}")
    if any(path == payload for _, path in picked):
        failures.append("占位值漏进了程序列表")

    # 2) 不勾 @全体：只有两个程序
    stub = SimpleNamespace(
        _pick_items=lambda title, items: [item[1] for item in items if item[1] != payload])
    picked, atall = console._pick_launch_targets(stub, targets)
    if picked != targets:
        failures.append(f"不勾 @全体 时程序列表不对：{picked}")
    if atall is not False:
        failures.append(f"不勾 @全体 时 atall 应为 False，实际 {atall!r}")

    # 3) 只勾 @全体：程序列表为空、atall 为真（仍然要写通知）
    stub = SimpleNamespace(_pick_items=lambda title, items: [payload])
    picked, atall = console._pick_launch_targets(stub, targets)
    if picked != [] or atall is not True:
        failures.append(f"只勾 @全体 时结果不对：{picked}, {atall!r}")

    # 4) 取消：什么都不做
    stub = SimpleNamespace(_pick_items=lambda title, items: [])
    picked, atall = console._pick_launch_targets(stub, targets)
    if picked != [] or atall is not False:
        failures.append(f"取消时结果不对：{picked}, {atall!r}")

    # 5) 弹窗里确实带了「@全体成员」这一项
    seen = {}
    stub = SimpleNamespace(_pick_items=lambda title, items: seen.update(lst=list(items)) or [])
    console._pick_launch_targets(stub, targets)
    labels = [name for name, _ in seen.get("lst") or []]
    if "@全体成员" not in labels:
        failures.append(f"弹窗里没有 @全体成员：{labels}")

    for line in failures:
        print(f"  [失败] {line}")
    if failures:
        print(f"开播勾选测试：{len(failures)} 项失败")
        return 1
    print("开播勾选测试：5 项全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
