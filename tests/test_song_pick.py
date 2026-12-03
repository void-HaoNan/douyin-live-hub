"""选歌打分回归测试（规则照搬 chorus_cover 的 pick_best_song）。

2026-11-14 真事故：中台 resolver 用「+100/+70/+55/-20 取第一条」，
脏歌名（「一下晴天」）让所有候选并列 -20，于是唱了《那天我俩在外面听你弹吉他呢》。
这里锁住新规则：硬条件淘汰 + 权重打分 + 50 分门槛，确认不了就不唱。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import song_pick

failures = []


def check(name: str, ok: bool, detail: str = "") -> None:
    if not ok:
        failures.append(f"{name}：{detail}" if detail else name)


def make(rows):
    return [song_pick.candidate_from_dict(r, r.get("source", "netease")) for r in rows]


def main() -> int:
    # 1) 干净歌名：原唱拿最高分，翻唱被扣分
    rows = [
        {"id": "1", "name": "晴天 (原唱 周杰伦)", "artists": "RyaVocal", "duration": 200000},
        {"id": "2", "name": "晴天", "artists": "周杰伦", "duration": 269000},
        {"id": "3", "name": "晴天 (女声版)", "artists": "GYBeat", "duration": 210000},
    ]
    best, status, _ = song_pick.pick_best_song(make(rows), "晴天")
    check("干净歌名能选中", status == "ok" and best is not None, status)
    check("选中的是原唱", best is not None and best.id == "2", best.name if best else "None")

    # 2) 脏歌名（一下晴天）：搜索返回的都是无关歌 —— 必须拒绝，不能唱
    rows = [
        {"id": "9", "name": "那天我俩在外面听你弹吉他呢,下着大雨", "artists": "0014556"},
        {"id": "10", "name": "爱太痛", "artists": "小恶魔"},
    ]
    best, status, _ = song_pick.pick_best_song(make(rows), "一下晴天")
    check("脏歌名不会乱选", best is None and status == "no_match", f"{status}/{best}")

    # 3) 包含关系：标题里带后缀可以命中（剩余 ≤12 字）
    rows = [{"id": "4", "name": "起风了 (Live)", "artists": "买辣椒也用券", "duration": 300000}]
    best, status, _ = song_pick.pick_best_song(make(rows), "起风了")
    check("带 Live 后缀仍能命中（扣分但不淘汰）", status == "ok" and best is not None, status)

    # 4) 伴奏版直接淘汰
    rows = [{"id": "5", "name": "孤勇者 (伴奏)", "artists": "陈奕迅", "duration": 250000}]
    best, status, _ = song_pick.pick_best_song(make(rows), "孤勇者")
    check("只有伴奏版时拒绝", best is None and status == "only_accompaniment", status)

    # 5) 点名歌手：歌手对不上的被硬淘汰
    rows = [
        {"id": "6", "name": "孤勇者", "artists": "某翻唱", "duration": 250000},
        {"id": "7", "name": "孤勇者", "artists": "陈奕迅", "duration": 250000},
    ]
    best, status, _ = song_pick.pick_best_song(make(rows), "孤勇者", "陈奕迅")
    check("点名歌手时按歌手过滤", best is not None and best.id == "7", best.id if best else "None")

    # 6) 差一个字（异体字）也能认
    rows = [{"id": "8", "name": "千千阕歌", "artists": "陈慧娴", "duration": 260000}]
    best, status, _ = song_pick.pick_best_song(make(rows), "千千阙歌")
    check("异体字差一字能命中", best is not None and status == "ok", status)

    # 7) 空候选
    best, status, _ = song_pick.pick_best_song([], "晴天")
    check("空候选返回 empty", best is None and status == "empty", status)

    # 8) 状态文案能失败也要能说话
    check("状态文案可读", "没找到能确认" in song_pick.status_text("no_match", "晴天"))

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("选歌打分：原唱优先、脏歌名拒绝、伴奏淘汰、歌手过滤、异体字命中，全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
