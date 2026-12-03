"""从对话记录里删掉指定观众名留下的行（实测/注入弹幕的收尾工具）。

只动 `data\\chat_log.jsonl`，并且**不动 events.jsonl**——中台按字节偏移读事件流，
删中间的行会让它把历史重播一遍。

顺带规则：注入行之后 20 秒内「大肥鱼」的回复算测试产物一起删；
但同一窗口里给真实观众发的欢迎（「头回见/头回来/来啦/稀客/头一回」）会保留。

用法：
    python tools/scrub_chat_rows.py --names 链路测试员,点歌测试员            # 演练
    python tools/scrub_chat_rows.py --names 链路测试员,点歌测试员 --apply    # 真删（先自动备份）
    python tools/scrub_chat_rows.py --names x --data D:\\某目录\\data
"""
from __future__ import annotations

import json
import os
import pathlib
import shutil
import sys
import time

DEFAULT_DATA = pathlib.Path(os.environ.get("PYMSS_DATA", ""))  # 用 --data 或环境变量指定
WELCOME_WORDS = ("头回见", "头回来", "来啦", "稀客", "头一回")


def main() -> int:
    args = sys.argv[1:]
    if "--names" not in args:
        raise SystemExit("必须给 --names a,b（要删的观众名）")
    names = {n.strip() for n in args[args.index("--names") + 1].split(",") if n.strip()}
    apply = "--apply" in args
    data = DEFAULT_DATA
    if "--data" in args:
        data = pathlib.Path(args[args.index("--data") + 1])
    log = data / "chat_log.jsonl"
    if not log.is_file():
        raise SystemExit(f"没有 {log}")

    rows = [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines() if line.strip()]
    test_ts = [float(row.get("ts") or 0) for row in rows if str(row.get("role")) in names]
    drop = set()
    for index, row in enumerate(rows):
        role = str(row.get("role"))
        stamp = float(row.get("ts") or 0)
        if role in names:
            drop.add(index)
            continue
        if role == "大肥鱼" and any(0 < stamp - base <= 20 for base in test_ts):
            text = str(row.get("text") or "")
            if any(word in text for word in WELCOME_WORDS):
                continue
            drop.add(index)

    print(f"{log}：共 {len(rows)} 行，要删 {len(drop)} 行")
    for index in sorted(drop):
        row = rows[index]
        print(f"  - {row.get('role')}: {str(row.get('text'))[:40]}")
    if not apply:
        print("演练结束（加 --apply 才真删，会先备份）")
        return 0
    if not drop:
        return 0
    backup = data / f"chat_log.jsonl.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    shutil.copy2(log, backup)
    kept = [row for index, row in enumerate(rows) if index not in drop]
    tmp = log.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in kept) + "\n",
                   encoding="utf-8", newline="\n")
    for line in tmp.read_text(encoding="utf-8").splitlines():
        json.loads(line)
    tmp.replace(log)
    print(f"✓ {len(rows)} → {len(kept)} 行，备份 {backup.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
