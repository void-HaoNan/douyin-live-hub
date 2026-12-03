"""Qt 噪声折叠 + 字体注册不再全量枚举（2026-11-12 日志侧小修）。

两件事：
1. `fonts.install()` 以前先调 `QFontDatabase.families()` 看字体在不在——这一次全量枚举会让
   DirectWrite 去探测 Fixedsys / Modern / Roman / Script / MS Serif 这些老式位图字体，
   每台机器每次启动刷 6 条 `CreateFontFaceFromHDC()` 失败。改成直接注册字体文件，不再枚举。
2. `QObject::killTimer` / `~QObject: Timers cannot be stopped from another thread` 是退出时
   Qt 的回收告警，不影响运行但会把日志刷满。这里装一个消息处理器：**只折叠这两类**，
   每 10 分钟汇总成一行报出来，其它 Qt 消息原样保留。
"""
from __future__ import annotations

import time

BENIGN = (
    "CreateFontFaceFromHDC",
    "QObject::killTimer",
    "~QObject: Timers cannot be stopped from another thread",
)

_state = {"at": 0.0, "count": 0, "handler": None, "installed": False}


def install(printer=print) -> None:
    """装上消息处理器；重复调用无副作用。"""
    if _state["installed"]:
        return
    try:
        from PySide6.QtCore import qInstallMessageHandler
    except Exception as error:  # noqa: BLE001 - 没有 Qt 就当没这回事
        printer(f"[界面] Qt 消息处理器未安装：{str(error)[:60]}")
        return

    def _handler(mode, context, message: str) -> None:  # Qt 回调签名固定，不能改名
        text = str(message or "")
        if not any(token in text for token in BENIGN):
            printer(f"Qt：{text}")
            return
        _state["count"] += 1
        now = time.time()
        if now - float(_state["at"] or 0) >= 600:
            if _state["count"] > 1:
                printer(f"Qt：已折叠 {_state['count']} 条字体/退出告警（不影响运行）")
            _state["at"] = now
            _state["count"] = 0

    _state["handler"] = _handler
    qInstallMessageHandler(_handler)
    _state["installed"] = True
    printer("[界面] Qt 告警已折叠（只保留字体/退出两类汇总）")


