"""观众活跃度调节解说节奏：安静多说、热闹让位。"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import screen_vision as sv
from lib import viewer_activity as va


def write_events(rows: list) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                     encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return handle.name


def main() -> int:
    failures = []

    # 这两个测试断言的是「正常」频率下的节奏：把说话频率固定成 normal，跑完还原
    from lib import settings as _settings

    _origin = _settings.get("chat.frequency")
    _settings.set("chat.frequency", "normal")
    try:
        return _run(failures)
    finally:
        _settings.set("chat.frequency", _origin)


def _run(failures) -> int:
    now = time.time()

    quiet_path = write_events([
        {"type": "chat", "nickname": "老观众", "text": "很久以前", "ts": now - 600},
        {"type": "mic", "nickname": "主播", "text": "麦克风不算", "ts": now - 5},
    ])
    busy_path = write_events([
        {"type": "chat", "nickname": f"观众{i}", "text": "在", "ts": now - i} for i in range(5)
    ])
    try:
        if va.level(now=now, path=quiet_path) != "quiet":
            failures.append("没人说话应判 quiet")
        if va.pace(now=now, path=quiet_path) >= 1.0:
            failures.append("安静时解说应该更勤（pace < 1）")

        if va.level(now=now, path=busy_path) != "busy":
            failures.append("五条弹幕应判 busy")
        if va.pace(now=now, path=busy_path) <= 1.0:
            failures.append("热闹时解说应该让位（pace > 1）")

        # 窗口外的不算
        old_path = write_events([{"type": "chat", "nickname": "x", "text": "旧", "ts": now - 120}])
        if va.chat_count(now=now, path=old_path) != 0:
            failures.append("两分钟前的弹幕不该算进一分钟窗口")
        os.unlink(old_path)

        # 节奏倍数真的影响冷却和开口判断
        quiet_cd = sv.next_cooldown(0, 0.0, 0.6)
        busy_cd = sv.next_cooldown(0, 0.0, 1.8)
        if not quiet_cd < sv.BASE_COOLDOWN < busy_cd:
            failures.append(f"冷却没随活跃度变化：{quiet_cd} / {busy_cd}")

        if not sv.decide(0.01, "", 3.0, 0, 0.6):
            failures.append("安静时三秒就该能说")
        if sv.decide(0.01, "", 3.0, 0, 1.8):
            failures.append("热闹时三秒不该说")
        if not sv.decide(0.01, "", 12.0, 0, 1.8):
            failures.append("热闹时憋到十二秒该说了")

        # 热门事件在热闹时依然优先进来（只是门槛更高）
        if not sv.decide(0.005, "钓到：鲤鱼", 6.0, 2, 1.8):
            failures.append("热闹时热门事件六秒该能说")

        # 快照字段
        snap = va.snapshot()
        for key in ("level", "chat_last_minute", "pace", "window"):
            if key not in snap:
                failures.append(f"快照缺字段 {key}")
    finally:
        for path in (quiet_path, busy_path):
            try:
                os.unlink(path)
            except OSError:
                pass

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 解说节奏：安静 0.6 倍（多说）、热闹 1.8 倍（让位），热门事件仍优先")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
