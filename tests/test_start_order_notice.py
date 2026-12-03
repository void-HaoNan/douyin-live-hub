"""启动顺序与开播通知的两个回归点（2026-11-10 现场问题）：

1. 点「启动直播」时服务顺序不对：AstrBot/QQ 排最后，通知文件先写好，插件在 QQ
   连上之前就把 3 次重试耗光（ApiNotAvailable）→ 群里收不到 @全体。
2. 冷启动后背景歌单一直停着：控制台抢在中台起来前发 resume，超时丢了，
   而中台只认 paused 标记、不会自己恢复。

这里只测「顺序」和「通知闭环」这两个纯逻辑，不启动任何真服务。
"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import ambient
import queue_svc
from console_helpers import SERVICES, start_order
from lib import live_notice, service_priority

TIER_IDS = {item["id"]: item["tier"] for item in SERVICES}
SOURCE_QUEUE = os.path.join(ROOT, "data", "queue_state.json")
SOURCE_AMBIENT = os.path.join(ROOT, "data", "ambient.json")


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def check_order() -> list[str]:
    failures = []
    ordered = [item["id"] for item in start_order()]
    if "hub" not in ordered or "netease" not in ordered or "watchdog" not in ordered:
        return [f"启动清单缺服务：{ordered}"]
    if ordered[-1] != "watchdog":
        failures.append(f"守护必须最后起（它会自己拉服务，先起会重复拉），实际最后是 {ordered[-1]}")
    for early in ("hub", "netease"):
        for late in ("astrbot", "snowluma"):
            if ordered.index(early) > ordered.index(late):
                failures.append(f"{early} 应排在 {late} 前面，实际 {ordered}")
    if TIER_IDS.get("watchdog", 0) <= TIER_IDS.get("astrbot", 0):
        failures.append("watchdog 的 tier 应大于 AstrBot")
    return failures


def check_priority_split() -> list[str]:
    failures = []
    fast, slow = service_priority.split([("中台8897",), ("守护",), ("AstrBot6186",)])
    if "中台8897" not in [tab[0] for tab in fast]:
        failures.append("中台应进快速批")
    if "守护" not in [tab[0] for tab in slow]:
        failures.append("守护应进慢速批（播放链路就绪后再起）")
    return failures


def check_notice() -> list[str]:
    failures = []
    with tempfile.TemporaryDirectory(prefix="live_notice_") as tmp:
        # 1) 插件一直不确认：刷满轮数后返回「可能没发出去」，且最后一轮 at 是新的
        stamps = []
        real_write = live_notice.write

        def spy(data_dir, text, groups, atall, stamp=None):
            got = real_write(data_dir, text, groups, atall, stamp=stamp)
            stamps.append(got)
            return got

        live_notice.write = spy
        try:
            result = live_notice.deliver(tmp, "开播啦", "123456", True,
                                         rounds=2, wait=0.3, sleep=lambda _s: None)
        finally:
            live_notice.write = real_write
        if "没等到" not in result:
            failures.append(f"插件没确认时应返回「没等到」，实际 {result}")
        if len(stamps) != 2:
            failures.append(f"应刷 2 轮通知，实际 {len(stamps)} 轮")
        if stamps and not stamps[-1] > stamps[0]:
            failures.append("每轮的 at 必须变大，否则插件会当成同一条跳过")
        with open(live_notice.notice_path(tmp), encoding="utf-8") as handle:
            payload = json.load(handle)
        if payload.get("atall") is not True or payload.get("groups") != "123456":
            failures.append(f"通知内容不对：{payload}")

        # 2) 插件写回 seen：立刻收手，而且报「已发出（@全体）」
        real_write(tmp, "开播啦", "123456", True)          # 先把一条真实时间的通知落盘
        with open(live_notice.seen_path(tmp), "w", encoding="utf-8") as handle:
            json.dump({"at": time.time() + 10_000}, handle)  # 插件记「已处理到未来」
        result = live_notice.deliver(tmp, "开播啦", "123456", True,
                                     rounds=3, wait=1.0, sleep=lambda _s: None)
        if "已发出（@全体）" not in result:
            failures.append(f"插件确认后应报已发出，实际 {result}")

        # 3) 没填群号：直接跳过，不写文件
        os.remove(live_notice.notice_path(tmp))
        result = live_notice.deliver(tmp, "开播啦", "", True, rounds=1, wait=0.1,
                                     sleep=lambda _s: None)
        if "跳过" not in result or os.path.exists(live_notice.notice_path(tmp)):
            failures.append(f"没填群号不该写通知，实际 {result}")
    return failures


def check_ambient_resume() -> list[str]:
    """退出时暂停、用户自己停 → 下次加载都保持暂停（2026-11-13 用户要求不自动恢复）。"""
    failures = []
    source_before = _sha(SOURCE_QUEUE)
    source_ambient_before = _sha(SOURCE_AMBIENT)
    with tempfile.TemporaryDirectory(prefix="ambient_state_") as tmp:
        original = ambient.STATE_FILE
        old_queue_state = queue_svc.STATE
        old_ambient_state = copy.deepcopy(ambient.STATE)
        old_engine = copy.deepcopy(ambient._ENGINE)
        ambient.STATE_FILE = os.path.join(tmp, "ambient.json")
        queue_svc.STATE = os.path.join(tmp, "queue_state.json")
        try:
            ambient.STATE.update({"paused": False, "paused_by_exit": False,
                                  "enabled": True, "songs": [{"id": "1", "name": "x"}]})
            ambient.pause(lambda _m: None, from_exit=True)
            if not ambient.STATE.get("paused_by_exit"):
                failures.append("退出暂停应留下 paused_by_exit 标记")
            ambient.load()
            if not ambient.STATE.get("paused"):
                failures.append("退出暂停后重新加载应保持暂停（不再自动恢复播放）")
            ambient.pause(lambda _m: None)
            if ambient.STATE.get("paused_by_exit"):
                failures.append("普通暂停不该留 paused_by_exit")
            ambient.load()
            if not ambient.STATE.get("paused"):
                failures.append("用户自己停的歌单，重启后不该自动播")

            # 点播放要把「退出时暂停」的那份拉回来，否则只放一首就断（顺序播放像坏了）
            ambient.STATE.update({"paused": False, "paused_by_exit": False})
            ambient.pause(lambda _m: None, from_exit=True)
            if not ambient.resume_after_exit():
                failures.append("退出时暂停的背景歌单，点播放应该被拉回来")
            if ambient.STATE.get("paused") or ambient.STATE.get("paused_by_exit"):
                failures.append("拉回来之后 paused / paused_by_exit 都该清掉")
            # 待命暂停下手动点歌/点下一首：要解除暂停，否则这首放完没人补歌（卡死）
            ambient.STATE.update({
                "paused": True, "paused_by_exit": False, "enabled": True,
                "songs": [{"id": "1", "name": "a"}, {"id": "2", "name": "b"},
                          {"id": "3", "name": "c"}],
                "playlist_id": "p1", "mode": "order",
            })
            ambient.STATE["progress"] = {"p1": 0}
            with mock.patch.object(ambient, "_queue_next_now", return_value=True):
                ambient.skip_current()
            for thread in threading.enumerate():
                if thread.name == "ambient-fill":
                    thread.join(timeout=2)
            if ambient.STATE.get("paused"):
                failures.append("待命暂停时点「下一首」，暂停应被解除（否则杀掉当前歌后静音）")
            if int((ambient.STATE.get("progress") or {}).get("p1", -1)) != 1:
                failures.append(f"顺序模式点下一首应推进到第 1 首（0 基），实际 "
                                f"{(ambient.STATE.get('progress') or {}).get('p1')}")
            ambient.STATE.update({"paused": True, "paused_by_exit": False})
            ambient.STATE["progress"] = {"p1": 2}
            if not ambient.play_from(index=2).get("ok"):
                failures.append("在列表里点歌应该成功")
            if ambient.STATE.get("paused"):
                failures.append("在列表里点歌后，暂停应被解除（否则只放一首就停）")

            # 用户自己按停的不该被播放键强行拉起来
            ambient.pause(lambda _m: None)
            if ambient.resume_after_exit():
                failures.append("普通暂停（用户自己停的）不该被播放键恢复")
            if not ambient.STATE.get("paused"):
                failures.append("普通暂停被误恢复成播放了")
        finally:
            ambient.STATE_FILE = original
            queue_svc.STATE = old_queue_state
            ambient.STATE.clear()
            ambient.STATE.update(old_ambient_state)
            ambient._ENGINE.clear()
            ambient._ENGINE.update(old_engine)
    if _sha(SOURCE_QUEUE) != source_before:
        failures.append(f"测试写到源码 data/queue_state.json：{SOURCE_QUEUE}")
    if _sha(SOURCE_AMBIENT) != source_ambient_before:
        failures.append(f"测试写到源码 data/ambient.json：{SOURCE_AMBIENT}")
    return failures


def main() -> int:
    failures = []
    failures += check_order()
    failures += check_priority_split()
    failures += check_notice()
    failures += check_ambient_resume()
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("启动顺序测试通过：中台/网易云先起、守护最后；通知等 QQ 确认；退出暂停不自动恢复")
    return 0


if __name__ == "__main__":
    sys.exit(main())
