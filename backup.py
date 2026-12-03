"""数据备份：付费规则、点歌历史、配置、音量。

两种用法：
- 手动：`python backup.py`（强制备一份）
- 自动：控制台退出时调 `run()`，24 小时内只备一次（时间戳记在 `data/backup_last.json`）

2026-11-08 之前这个脚本没人调用，README 写的「定期备份」实际不存在；现在挂到控制台退出流程，
并且用 `due()` 限流，避免每次开开关关都堆一份。
"""
from __future__ import annotations

import json
import os
import shutil
import time

HERE = os.path.dirname(os.path.abspath(__file__))
DEST = os.path.join(HERE, "backups")
DATA = os.path.join(HERE, "data")
FILES = ["play_history.json", "player_volume.json", "config.json"]
STAMP = os.path.join(DATA, "backup_last.json")
INTERVAL = 24 * 3600
KEEP = 30


def last_at(stamp_file: str | None = None) -> float:
    path = stamp_file or STAMP
    try:
        with open(path, "r", encoding="utf-8") as handle:
            return float(json.load(handle).get("at") or 0)
    except Exception:  # noqa: BLE001 - 没有时间戳就是「从没备过」
        return 0.0


def due(interval: int = INTERVAL, stamp_file: str | None = None) -> bool:
    """距上次备份是否超过 interval 秒。"""
    return time.time() - last_at(stamp_file) >= interval


def run(force: bool = False, interval: int = INTERVAL, data_dir: str | None = None,
        dest_dir: str | None = None, stamp_file: str | None = None) -> dict:
    data_dir = data_dir or DATA
    dest_dir = dest_dir or DEST
    if not force and not due(interval, stamp_file):
        return {"ok": True, "skipped": True, "reason": "还没到备份间隔"}
    os.makedirs(dest_dir, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    saved = []
    for name in FILES:
        src = os.path.join(data_dir, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(dest_dir, f"{name}.{stamp}"))
            saved.append(name)
    # 每种文件只留最近 KEEP 份
    for name in FILES:
        items = sorted(f for f in os.listdir(dest_dir) if f.startswith(name + "."))
        for old in items[:-KEEP]:
            os.remove(os.path.join(dest_dir, old))
    path = stamp_file or STAMP
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump({"at": time.time(), "stamp": stamp, "saved": saved},
                      handle, ensure_ascii=False)
    except OSError:
        pass
    return {"ok": True, "stamp": stamp, "saved": saved}


def main() -> int:
    info = run(force=True)
    print(f"备份完成 {info['stamp']}: {', '.join(info['saved']) or '无文件'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
