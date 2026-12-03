"""开播通知：写 `data/live_notice.json`，并盯 `live_notice_seen.json` 确认插件真的发出去了。

为什么要闭环（2026-11-10 定位）：QQ 适配器冷启动要 60 秒上下才连上，而 AstrBot 插件
只重试 3 次（每次 3 秒）就把这次通知记成「发过了」扔掉——`ApiNotAvailable` 就是这么丢的
（14:02、14:04 两次都丢，14:05 才成功）。插件源码不能改，所以这里每 20 秒把通知的 `at`
刷新一次（最多 9 轮 ≈ 3 分钟）：QQ 什么时候连上，插件下一轮读到新 `at` 就会发；
插件发成功会写 `live_notice_seen.json` 的 `at`，这里一旦看到就能收手，不会重复发。
"""

from __future__ import annotations

import json
import os
import time

#: 每轮等多久（插件 3 秒一轮，给足余量）
WAIT_PER_ROUND = 20.0
#: 最多刷几轮（3 分钟）
ROUNDS = 9


def notice_path(data_dir: str) -> str:
    return os.path.join(data_dir, "live_notice.json")


def seen_path(data_dir: str) -> str:
    return os.path.join(data_dir, "live_notice_seen.json")


def write(data_dir: str, text: str, groups: str, atall: bool, stamp: float | None = None) -> float:
    """写一份开播通知，返回这次用的 at。"""
    moment = time.time() if stamp is None else float(stamp)
    path = notice_path(data_dir)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump({"at": moment, "text": text, "groups": groups, "atall": bool(atall)},
                  handle, ensure_ascii=False)
    return moment


def seen_at(data_dir: str) -> float:
    """插件最近一次处理到哪个 at（读不到就是 0）。"""
    try:
        with open(seen_path(data_dir), encoding="utf-8-sig") as handle:
            return float((json.load(handle) or {}).get("at") or 0)
    except (OSError, ValueError, json.JSONDecodeError):
        return 0.0


def deliver(
    data_dir: str,
    text: str,
    groups: str,
    atall: bool,
    rounds: int = ROUNDS,
    wait: float = WAIT_PER_ROUND,
    on_state=None,
    sleep=time.sleep,
    clock=time.time,
) -> str:
    """刷通知直到插件确认发送，返回一句给界面看的结果。

    rounds / wait / sleep / clock 都可注入，测试里不用真等 3 分钟。
    """
    text = str(text or "").strip()
    groups = str(groups or "").strip()
    if not text or not groups:
        return "开播通知：没填群号或内容，跳过"
    for attempt in range(1, max(1, int(rounds)) + 1):
        stamp = write(data_dir, text, groups, atall, stamp=clock())
        if on_state is not None:
            on_state(f"开播通知：等 QQ 机器人连上（第 {attempt} 次）")
        deadline = clock() + wait
        while clock() < deadline:
            if seen_at(data_dir) >= stamp - 0.001:
                return "开播通知已发出" + ("（@全体）" if atall else "")
            sleep(min(1.0, max(0.05, wait / 20)))
    return f"开播通知：等了 {int(rounds * wait)} 秒没等到 QQ 机器人，可能没发出去"
