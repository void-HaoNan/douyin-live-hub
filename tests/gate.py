"""提交门槛：一条命令跑完 ruff（棘轮）+ 全部单测 + 界面基本检查；冒烟要显式打开。

用法：
    python -X utf8 tests/gate.py                # ruff + 单测 + 界面？不，界面也要 --shots
    python -X utf8 tests/gate.py --shots        # 额外做界面基本检查（窗口尺寸/不是黑屏）
    python -X utf8 tests/gate.py --smoke        # 额外跑冒烟（注意：会真的点歌并 skip）
    python -X utf8 tests/gate.py --update-baseline   # 把当前 ruff 条数记为基线

设计原则（吃过返工的亏）：
- ruff 用「棘轮」：记下每个文件当前的告警条数，只允许变少不允许变多。
  全量清零不现实（历史文件几百条），但至少不让新代码把数字推高。
- 单测逐个文件跑子进程：一个挂了不影响其它，失败信息也能定位到文件；
  偶发抽风（Qt 离屏）自动重试一次，完整输出落 tests/logs/。
- 依赖中台（8897）的测试，中台没起就跳过并明说，不算失败。
- **冒烟默认不跑**：`tests/smoke.py` 会往直播队列真的提交一首歌、还会 /skip，
  直播时跑它等于当着观众换歌。要跑就明确加 --smoke。
- 界面检查只看结构（窗口尺寸、画面不是全黑），不比对像素——
  直播间内容每秒都在变，像素对比只会天天误报。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BASELINE = os.path.join(HERE, "ruff_baseline.json")
HUB_URL = "http://127.0.0.1:8897"

# 走真名而不是 import，避免 gate 自己把项目模块加载起来改到状态
SKIP_TESTS = {"gate.py", "smoke.py"}
HUB_TESTS = {"test_plugin_tools.py", "test_plugin_billing.py", "test_tools.py",
             "test_plugin_live_ctx.py"}


def console_window_match(title: str, process_name: str) -> bool:
    return (str(title or "").strip() == "大肥鱼直播控制台"
            and str(process_name or "").lower() in ("python.exe", "pythonw.exe"))


def _run(cmd: list, timeout: int = 300) -> tuple:
    try:
        proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True,
                              encoding="utf-8", errors="ignore", timeout=timeout)
        return proc.returncode, (proc.stdout or "") + (proc.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, f"超时（>{timeout}s）"
    except Exception as error:  # noqa: BLE001 - 门槛脚本自己不能崩
        return 1, f"执行失败：{error}"


def hub_alive() -> bool:
    try:
        with socket.create_connection(("127.0.0.1", 8897), timeout=1.5):
            return True
    except OSError:
        return False


# ---------- ruff 棘轮 ----------
def ruff_cmd() -> list | None:
    """找真正的 ruff：优先 PATH 上的 ruff.exe，其次当前解释器装了 ruff。

    2026-11-07：以前直接 `sys.executable -m ruff`，而打包版 runtime 没装 ruff，
    输出为空被当成「0 条」，棘轮一直在空转——门槛等于没关。
    """
    exe = shutil.which("ruff")
    if exe:
        return [exe]
    try:
        import importlib.util

        if importlib.util.find_spec("ruff") is not None:
            return [sys.executable, "-m", "ruff"]
    except Exception:  # noqa: BLE001 - 找不到就是找不到
        pass
    return None


def ruff_counts(files: list) -> dict:
    cmd = ruff_cmd()
    if cmd is None:
        raise RuntimeError("找不到 ruff：装一个（pip install ruff）或把 ruff.exe 放进 PATH")
    code, out = _run(cmd + ["check", *files, "--output-format", "concise"], timeout=180)
    counts = {}
    for line in out.splitlines():
        # 形如 控制台.py:123:4: BLE001 ...
        parts = line.split(":", 3)
        if len(parts) < 4:
            continue
        name = parts[0].strip()
        if not name.endswith(".py"):
            continue
        counts[name] = counts.get(name, 0) + 1
    return counts


def check_ruff(update: bool) -> tuple:
    files = sorted(name for name in os.listdir(ROOT) if name.endswith(".py"))
    files += sorted(os.path.join("lib", name) for name in os.listdir(os.path.join(ROOT, "lib"))
                    if name.endswith(".py"))
    files += sorted(os.path.join("tests", name) for name in os.listdir(HERE)
                    if name.endswith(".py") and name.startswith(("test_", "stress_")))
    try:
        current = ruff_counts(files)
    except RuntimeError as error:
        print(f"  ruff：{error}")
        return False, str(error)
    if update or not os.path.isfile(BASELINE):
        with open(BASELINE, "w", encoding="utf-8") as handle:
            json.dump(current, handle, ensure_ascii=False, indent=2, sort_keys=True)
        total = sum(current.values())
        print(f"  ruff：已写入基线（{len(current)} 个文件，共 {total} 条）")
        return True, f"基线 {total} 条"
    baseline = json.load(open(BASELINE, encoding="utf-8"))
    worse = []
    for name, count in sorted(current.items()):
        allowed = int(baseline.get(name, 0))
        if count > allowed:
            worse.append(f"{name} {allowed}→{count}")
    improved = sum(int(baseline.get(n, 0)) - c for n, c in current.items() if c < int(baseline.get(n, 0)))
    if worse:
        for item in worse:
            print("  ruff 变多：", item)
        return False, "新增 %d 处告警" % sum(
            1 for name, count in current.items() if count > int(baseline.get(name, 0)))
    note = f"共 {sum(current.values())} 条（比基线少 {improved}）" if improved else f"共 {sum(current.values())} 条"
    print(f"  ruff：{note}")
    return True, note


# ---------- 单测 ----------
def run_tests(hub_ok: bool) -> tuple:
    tests = sorted(name for name in os.listdir(HERE)
                   if name.startswith("test_") and name.endswith(".py")
                   and name not in SKIP_TESTS)
    failed, passed, skipped, retried = [], 0, [], []
    log_dir = os.path.join(HERE, "logs")
    os.makedirs(log_dir, exist_ok=True)

    def once(name: str) -> tuple:
        code, out = _run([sys.executable, "-X", "utf8", os.path.join("tests", name)], timeout=180)
        if code != 0:
            # 失败时把完整输出存下来，方便回头看，不用靠猜
            with open(os.path.join(log_dir, name + ".log"), "w", encoding="utf-8") as handle:
                handle.write(out)
        return code, out

    for name in tests:
        if not hub_ok and name in HUB_TESTS:
            skipped.append(name)
            continue
        code, out = once(name)
        if code == 0:
            passed += 1
            print(f"  ✓ {name}")
            continue
        # Qt/离屏这类测试偶发抽风：重试一次，还挂才算失败
        code, out = once(name)
        if code == 0:
            passed += 1
            retried.append(name)
            print(f"  ✓ {name}（重试后通过）")
            continue
        failed.append(name)
        tail = [line for line in out.strip().splitlines() if line.strip()][-3:]
        print(f"  ✗ {name} → " + " | ".join(line[:100] for line in tail))
        print(f"    完整输出：tests/logs/{name}.log")

    note = f"{passed} 通过"
    if retried:
        note += f"（其中 {len(retried)} 个重试后过：{', '.join(retried)}）"
    if skipped:
        note += f"、{len(skipped)} 跳过（中台没起）"
    if failed:
        note += f"、{len(failed)} 失败：{', '.join(failed)}"
    return not failed, note


# ---------- 冒烟 ----------
def run_smoke(hub_ok: bool) -> tuple:
    if not hub_ok:
        print("  冒烟：跳过（中台 8897 没起）")
        return True, "跳过"
    code, out = _run([sys.executable, "-X", "utf8", os.path.join("tests", "smoke.py")], timeout=300)
    lines = [line for line in out.strip().splitlines() if line.strip()]
    for line in lines[-6:]:
        print("   ", line[:140])
    return code == 0, "通过" if code == 0 else "失败"


# ---------- 界面基本检查 ----------
def run_shots() -> tuple:
    """抓控制台窗口，检查尺寸对、画面不是全黑；顺便把截图存到 tests/shots/。"""
    try:
        import ctypes
        import ctypes.wintypes as wt

        from PySide6.QtGui import QGuiApplication, QImage
    except Exception as error:  # noqa: BLE001 - 没有 PySide6 就跳过
        print(f"  界面检查：跳过（{str(error)[:60]}）")
        return True, "跳过"

    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    found = []

    def enum_proc(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value.strip() != "大肥鱼直播控制台":
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            import psutil

            process_name = psutil.Process(pid.value).name()
        except Exception:  # noqa: BLE001 - 进程刚退出就跳过这个候选
            return True
        if console_window_match(buf.value, process_name):
            found.append(hwnd)
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(enum_proc), 0)
    if not found:
        print("  界面检查：跳过（控制台没开）")
        return True, "跳过"

    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841
    hwnd = found[0]
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top

    hdc_window = user32.GetDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
    hbitmap = gdi32.CreateCompatibleBitmap(hdc_window, width, height)
    gdi32.SelectObject(hdc_mem, hbitmap)
    if not user32.PrintWindow(hwnd, hdc_mem, 2):
        gdi32.DeleteObject(hbitmap)
        gdi32.DeleteDC(hdc_mem)
        user32.ReleaseDC(hwnd, hdc_window)
        return False, "PrintWindow 读取控制台失败"

    class BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    header = BITMAPINFOHEADER()
    header.biSize = ctypes.sizeof(BITMAPINFOHEADER)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(hdc_mem, hbitmap, 0, height, buffer, ctypes.byref(header), 0)
    crop = QImage(buffer, width, height, width * 4, QImage.Format_RGB32).copy()
    gdi32.DeleteObject(hbitmap)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(hwnd, hdc_window)
    shots = os.path.join(HERE, "shots")
    os.makedirs(shots, exist_ok=True)
    path = os.path.join(shots, time.strftime("console-%Y%m%d-%H%M%S.png"))
    crop.save(path, "PNG")

    # 亮度：把图缩到 32x32 采均值，全黑说明窗口没画出来
    small = crop.scaled(32, 32)
    total = 0
    samples = 0
    for y in range(0, 32, 2):
        for x in range(0, 32, 2):
            color = small.pixelColor(x, y)
            total += (color.red() + color.green() + color.blue()) / 3
            samples += 1
    brightness = total / max(1, samples)

    problems = []
    if abs(width - 844) > 2 or abs(height - 1024) > 2:
        problems.append(f"窗口尺寸 {width}x{height}（应 844x1024）")
    if brightness < 25:
        problems.append(f"画面偏黑（亮度 {brightness:.0f}/255）")
    print(f"  界面：{width}x{height} 亮度 {brightness:.0f} → {path}")
    if problems:
        for item in problems:
            print("    问题：", item)
        return False, "；".join(problems)
    return True, f"{width}x{height} 亮度 {brightness:.0f}"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true",
                        help="跑冒烟（会真的点歌并 skip，直播时别加）")
    parser.add_argument("--shots", action="store_true")
    parser.add_argument("--update-baseline", action="store_true")
    args = parser.parse_args()

    started = time.time()
    hub_ok = hub_alive()
    print(f"提交门槛（中台 {'在跑' if hub_ok else '没起'}）")
    results = []

    print("[1/4] ruff 棘轮")
    results.append(("ruff",) + check_ruff(args.update_baseline))

    print("[2/4] 单元测试")
    results.append(("测试",) + run_tests(hub_ok))

    print("[3/4] 冒烟")
    if not args.smoke:
        print("  冒烟：跳过（它会真的提交一首歌并 skip，要跑加 --smoke）")
        results.append(("冒烟", True, "跳过"))
    else:
        results.append(("冒烟",) + run_smoke(hub_ok))

    print("[4/4] 界面基本检查")
    if args.shots:
        results.append(("界面",) + run_shots())
    else:
        print("  界面：没加 --shots，跳过")
        results.append(("界面", True, "跳过"))

    print(f"\n用时 {time.time() - started:.1f}s")
    bad = [name for name, ok, _note in results if not ok]
    for name, ok, note in results:
        print(f"  {'✓' if ok else '✗'} {name}：{note}")
    if bad:
        print("门槛未通过：" + "、".join(bad))
        return 1
    print("门槛通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
