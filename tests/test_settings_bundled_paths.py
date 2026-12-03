"""包内自带依赖的路径推导：没填时按 <包>/_vendor/... 找，找不到就空着。

2026-11-12 换机演练：新用户解包后 13 个 path.* 全是空串，中台能起来但桌宠、
语音合成、网易云、AstrBot 一个都起不来。这里锁住推导规则，重点四条：

1. 只有**真实存在**才推导——不把「没装」显示成「装了」；
2. 用户填过的值永远优先；
3. 推导只影响读取，**不写** data/settings.json；
4. 系统里装的（直播伴侣 / OBS）不在推导表里，该空还是空。
"""
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="settings-bundled-") as tmp:
        # 存储与「包根」都指到临时目录，测完自动删，绝不碰真配置
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        old_here = settings.HERE
        settings.HERE = tmp
        try:
            # 1. 包里没有 → 仍然是空，不瞎猜不创造
            assert settings.get("path.pet_dir") == "", "包里没有就不该推导"
            assert settings.bundled_path("path.pet_dir") == ""

            # 2. 随包带上了 → 推导出来
            pet = os.path.join(tmp, "_vendor", "dsh-pet")
            os.makedirs(pet)
            assert settings.get("path.pet_dir") == pet
            assert settings.bundled_path("path.pet_dir") == pet

            # 3. 文件型依赖（path.python 指的是 exe 本身）
            runtime = os.path.join(tmp, "runtime")
            os.makedirs(runtime)
            py = os.path.join(runtime, "python.exe")
            with open(py, "w", encoding="utf-8"):
                pass
            assert settings.get("path.python") == py

            # 4. 用户自己填的永远优先
            settings.set("path.pet_dir", r"C:\自建\桌宠")
            assert settings.get("path.pet_dir") == r"C:\自建\桌宠"

            # 5. 不在推导表里的（系统装的应用）该空还是空
            assert settings.get("path.douyin_app") == ""
            assert settings.bundled_path("path.douyin_app") == ""

            # 6. 推导不写盘：文件里只该有用户显式设过的那一项
            with open(settings.FILE, encoding="utf-8") as handle:
                data = json.load(handle)
            assert data == {"path.pet_dir": r"C:\自建\桌宠"}, data
        finally:
            settings.HERE = old_here

    print("test_settings_bundled_paths OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
