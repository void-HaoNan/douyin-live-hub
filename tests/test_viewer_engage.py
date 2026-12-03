"""主动互动的判定测试：只在游戏模式、有在场观众、没人在说话、间隔够久时才搭话。

不联网：模型那一步换成假函数，只验「挑谁、能不能说、话里有没有名字和内容」。
"""
import json
import os
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import viewer_engage as ve


def write_events(rows: list) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False,
                                       encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        return handle.name


def main() -> int:
    failures = []
    now = time.time()

    # 1) 只认两分钟内、真人、非屏蔽词
    path = write_events([
        {"type": "chat", "nickname": "小猫", "text": "晚上好", "ts": now - 10},
        {"type": "chat", "nickname": "主播", "text": "主播自己的话", "ts": now - 10},
        {"type": "chat", "nickname": "老观众", "text": "很久以前", "ts": now - 600},
        {"type": "chat", "nickname": "傻逼观众", "text": "脏名字", "ts": now - 5},
        {"type": "mic", "nickname": "小猫", "text": "麦克风不算", "ts": now - 5},
    ])
    old_events, old_chat = ve.EVENTS, ve.CHAT
    ve.EVENTS = path
    try:
        names = [c["name"] for c in ve.recent_viewers(now)]
        if names != ["小猫"]:
            failures.append(f"在场观众筛选不对：{names}")

        # 2) 只在游戏模式下才主动搭话
        real_active = ve.game_mode.active
        ve.game_mode.active = lambda: False
        ok, why = ve.should_engage(now)
        if ok:
            failures.append(f"不在游戏模式却要搭话：{why}")
        ve.game_mode.active = lambda: True

        # 3) 有人正在说话不抢
        ok, why = ve.should_engage(now, speaking=True)
        if ok:
            failures.append(f"有人在说话还要搭话：{why}")

        # 4) 间隔不够不搭
        ve._STATE["last_at"] = now - 5
        ok, _why = ve.should_engage(now)
        if ok:
            failures.append("刚搭过 5 秒又搭")
        ve._STATE["last_at"] = 0.0

        # 5) 同一个人短时间内不重复搭（10 分钟内，刚搭过 60 秒）
        ve._STATE["last_at"] = now - 60
        ve._STATE["last_name"] = "小猫"
        picked = ve.pick_viewer(ve.recent_viewers(now), now)
        if picked is not None:
            failures.append(f"同一个人不该被连续点名：{picked}")
        ve._STATE["last_name"] = ""

        # 6) 提示词里必须有名字、内容、状态
        viewer = {"name": "小猫", "text": "今天雨好大", "ts": now}
        prompt = ve.build_prompt(viewer, {"time": 900, "season": "spring", "weather": "rain"},
                                 [{"name": "小猫", "text": "今天雨好大"}])
        for token in ("小猫", "今天雨好大", "春季"):
            if token not in prompt:
                failures.append(f"提示词缺 {token}：{prompt[:80]}")

        # 7) 模型不给内容时用模板兜底，且带上名字
        ve._ask = lambda *a, **k: ""
        line = ve.compose(viewer, {"time": 900, "season": "spring", "weather": "rain"}, [])
        if "小猫" not in line:
            failures.append(f"模板兜底没带名字：{line}")

        # 8) 表情会被清掉
        if "🐱" in ve.clean_line("可爱🐱"):
            failures.append("表情没清掉")

        # 9) 没观众时 tick 不产出
        ve.EVENTS = write_events([])
        ve._STATE["last_at"] = 0.0
        if ve.tick(lambda *_: None) != "":
            failures.append("没观众却说了话")
    finally:
        ve.EVENTS, ve.CHAT = old_events, old_chat
        ve.game_mode.active = real_active
        try:
            os.unlink(path)
        except OSError:
            pass

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 主动互动：筛选观众、游戏模式门控、间隔与去重、提示词与兜底都正确")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
