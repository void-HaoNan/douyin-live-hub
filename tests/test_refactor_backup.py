from __future__ import annotations

import hashlib
import os
import sys
import tempfile
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    failures = []
    try:
        from tools import refactor_backup as backup
    except ImportError as error:
        print(f"FAIL 备份工具尚不可导入：{type(error).__name__}: {error}")
        return 1

    with tempfile.TemporaryDirectory() as tmp:
        target = Path(tmp) / "rollback"
        target.mkdir()
        if backup.backup_destination(target) is not False:
            failures.append("已有回滚目录必须拒绝覆盖")
        if not target.is_dir():
            failures.append("拒绝覆盖后原目录不应被删除")

        source = Path(tmp) / "a.py"
        payload = b"print('ok')\n"
        source.write_bytes(payload)
        row = backup.manifest_row(source)
        if row["size"] != len(payload):
            failures.append(f"manifest 大小不对：{row}")
        if row["sha256"] != hashlib.sha256(payload).hexdigest():
            failures.append(f"manifest 哈希不对：{row}")

        fresh = Path(tmp) / "new-backup"
        if backup.backup_destination(fresh) is not True or not fresh.is_dir():
            failures.append("全新回滚目录应创建成功")
        if backup.backup_destination(fresh) is not False:
            failures.append("第二次创建同一目录必须失败")

        nested = Path(tmp) / "nested"
        nested.mkdir()
        nested_source = nested / "same.py"
        nested_source.write_text("value = 1\n", encoding="utf-8")
        relative = backup.manifest_row(nested_source, root=tmp)
        if relative["path"] != "nested/same.py":
            failures.append(f"manifest 应保留相对路径：{relative}")

        source_root = Path(tmp) / "source"
        runtime_root = Path(tmp) / "runtime"
        (source_root / "lib").mkdir(parents=True)
        (runtime_root / "data").mkdir(parents=True)
        (source_root / "lib" / "song_intent.py").write_text(
            "def decide():\n    return 'cover'\n", encoding="utf-8")
        (source_root / "hub.py").write_text(
            "POST = '/song/request'\nGIFT = 'gift_credits.json'\nART = '/art'\n"
            "COST = settings.get('song.cost')\n",
            encoding="utf-8")
        (source_root / "lib" / "settings.py").write_text(
            "SCHEMA = {\n"
            "    'song.cost': {'type': int},\n"
            "    'live.danmaku_count': {\n"
            "        'type': int,\n"
            "    },\n"
            "}\n".replace("'", '"'), encoding="utf-8")
        (runtime_root / "data" / "settings.json").write_text(
            '{"song.cost": 10}\n', encoding="utf-8")
        output = Path(tmp) / "backups" / "snapshot"
        result = backup.run_backup(output, {"source": source_root, "runtime": runtime_root})
        if not (output / "source" / "hub.py").is_file():
            failures.append("完整源码没有复制")
        if not (output / "runtime" / "data" / "settings.json").is_file():
            failures.append("运行数据没有复制")
        if result.get("files", 0) != 4:
            failures.append(f"manifest 文件数不对：{result}")
        audit = result.get("audit") or {}
        expected_lists = {"song_commands", "gift_flow", "settings", "media_flow"}
        if set(audit) != expected_lists:
            failures.append(f"审计清单应为四类：{sorted(audit)}")
        for key in ("song_commands", "gift_flow", "media_flow"):
            if not audit.get(key):
                failures.append(f"backups 路径不应导致 {key} 清单为空")
        setting_keys = {row.get("key") for row in audit.get("settings", [])}
        if setting_keys != {"song.cost", "live.danmaku_count"}:
            failures.append(f"多行 SCHEMA 项也必须被审计：{setting_keys}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("备份工具测试通过：拒绝覆盖 / 哈希 / 新目录")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
