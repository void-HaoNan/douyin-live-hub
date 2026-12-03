"""只读捕获指定 Python 顶层窗口：python tests/window_shot.py 标题 输出.png"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import sys

import psutil
from PySide6.QtGui import QGuiApplication, QImage


def find_window(title: str, window_id: int | None = None):
    user32 = ctypes.windll.user32
    matches = []

    def visit(hwnd, _):
        if window_id is not None and hwnd != window_id:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if not length:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value.strip() != title:
            return True
        pid = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        try:
            name = psutil.Process(pid.value).name().lower()
        except Exception:  # noqa: BLE001 - 进程退出时不纳入候选
            return True
        if name in ("python.exe", "pythonw.exe"):
            matches.append((hwnd, pid.value))
        return True

    user32.EnumWindows(ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)(visit), 0)
    if not matches:
        raise RuntimeError(f"找不到窗口：{title}")
    if len(matches) > 1:
        raise RuntimeError(f"窗口标题不唯一：{title} -> {matches}")
    return matches[0]


def capture(title: str, output: str, window_id: int | None = None):
    hwnd, pid = find_window(title, window_id)
    app = QGuiApplication.instance() or QGuiApplication([])  # noqa: F841 - 保持应用实例
    user32 = ctypes.windll.user32
    gdi32 = ctypes.windll.gdi32
    rect = wt.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        raise RuntimeError(f"窗口尺寸异常：{width}x{height}")
    hdc_window = user32.GetDC(hwnd)
    hdc_mem = gdi32.CreateCompatibleDC(hdc_window)
    hbitmap = gdi32.CreateCompatibleBitmap(hdc_window, width, height)
    gdi32.SelectObject(hdc_mem, hbitmap)
    if not user32.PrintWindow(hwnd, hdc_mem, 2):
        raise RuntimeError("PrintWindow 失败")

    class Header(ctypes.Structure):
        _fields_ = [("biSize", wt.DWORD), ("biWidth", wt.LONG), ("biHeight", wt.LONG),
                    ("biPlanes", wt.WORD), ("biBitCount", wt.WORD),
                    ("biCompression", wt.DWORD), ("biSizeImage", wt.DWORD),
                    ("biXPelsPerMeter", wt.LONG), ("biYPelsPerMeter", wt.LONG),
                    ("biClrUsed", wt.DWORD), ("biClrImportant", wt.DWORD)]

    header = Header()
    header.biSize = ctypes.sizeof(Header)
    header.biWidth = width
    header.biHeight = -height
    header.biPlanes = 1
    header.biBitCount = 32
    buffer = ctypes.create_string_buffer(width * height * 4)
    gdi32.GetDIBits(hdc_mem, hbitmap, 0, height, buffer, ctypes.byref(header), 0)
    image = QImage(buffer, width, height, width * 4, QImage.Format_RGB32).copy()
    gdi32.DeleteObject(hbitmap)
    gdi32.DeleteDC(hdc_mem)
    user32.ReleaseDC(hwnd, hdc_window)
    if not image.save(output, "PNG"):
        raise RuntimeError(f"截图保存失败：{output}")
    return {"title": title, "pid": pid, "width": width, "height": height, "path": output}


if __name__ == "__main__":
    if len(sys.argv) not in (3, 4):
        raise SystemExit("用法：python tests/window_shot.py 窗口标题 输出.png [窗口句柄]")
    print(capture(sys.argv[1], sys.argv[2], int(sys.argv[3]) if len(sys.argv) == 4 else None))
