"""设置注册表单一来源的测试：老文件只导入一次，写设置绝不再碰老文件。

全程在临时目录里跑，不碰 data/ 下的真实文件。
"""
import json
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings  # noqa: E402


def _write(path: str, data: dict) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)


def _read(path: str) -> dict:
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


def main() -> int:
    tmp = tempfile.mkdtemp(prefix="dsh-settings-")
    try:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._cache["mtime"] = None
        settings._cache["data"] = {}

        reply = os.path.join(tmp, "reply_mode.json")
        _write(reply, {"voice": False, "updated": 1.0})

        # 1) 第一次启动：老文件里的值搬进注册表（备用接口只在这一步起作用）
        settings.import_legacy()
        assert settings.get("voice.reply") is False

        # 2) 写设置只落 settings.json，老文件一个字节都不变
        settings.set("voice.reply", True)
        assert settings.get("voice.reply") is True
        assert _read(reply)["voice"] is False, _read(reply)
        assert _read(reply)["updated"] == 1.0, "老文件被改写了"

        # 3) 再导入一次不会把用户改过的值冲掉
        settings.import_legacy()
        assert settings.get("voice.reply") is True

        # 4) 老文件不存在也能正常读写（删掉老文件是最终形态）
        os.remove(reply)
        settings.set("voice.reply", False)
        assert settings.get("voice.reply") is False
        assert not os.path.exists(reply), "写设置时又把老文件建出来了"

        # 5) 没有老文件和注册表值时按 SCHEMA 默认
        assert settings.get("mic.enabled") is True

        # 6) 没有老文件对照的键不会被写文件
        before = sorted(os.listdir(tmp))
        settings.set("screen.interval", 4.0)
        assert sorted(os.listdir(tmp)) == before

        print("PASS 单一来源：老文件只导入/写设置不碰老文件/重复导入不覆盖/老文件删掉照常工作")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        settings.DATA_DIR = os.path.join(ROOT, "data")
        settings.FILE = os.path.join(ROOT, "data", "settings.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
