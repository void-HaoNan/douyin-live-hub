"""设置注册表的最小测试：默认值、写入、类型纠正、未注册键。

全程在临时目录里跑，绝不碰 data/settings.json——以前真把测试值（screen.interval=5）
写进过用户配置，用户设置页显示成 5 秒。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import settings


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="settings-test-") as tmp:
        # 把存储指到临时目录：读写都落这里，测完自动删
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._cache["mtime"] = None
        settings._cache["data"] = {}

        assert settings.get("screen.interval") == 8.0
        assert settings.get("desktop.enabled") is False

        settings.set("screen.interval", "5")      # 字符串要能转成 float
        assert settings.get("screen.interval") == 5.0
        settings.set("voice.reply", "false")      # 字符串要能转成 False
        assert settings.get("voice.reply") is False
        settings.set("voice.direct_context", 12)
        assert settings.all()["voice.direct_context"] == 12

        assert settings.SCHEMA["song.require_gift"]["label"] == "唱歌礼物"
        assert settings.SCHEMA["song.cost"]["label"] == "唱歌费用"
        assert settings.SCHEMA["song.cost"]["unit"] == "最小礼物单位"
        assert settings.SCHEMA["song.moderator_free"]["label"] == "房管唱歌免费"
        assert settings.NUMERIC_BOUNDS["song.cost"] == (1, 1000, 1)
        for invalid in (0, 1001):
            try:
                settings.validated_value("song.cost", invalid)
            except ValueError:
                pass
            else:
                raise AssertionError(f"song.cost={invalid} 应拒绝")
        assert settings.validated_value("song.cost", 1) == 1
        assert settings.validated_value("song.cost", 1000) == 1000

        try:
            settings.get("不存在的键")
        except KeyError:
            pass
        else:
            raise AssertionError("未注册键应该报 KeyError")

        kinds = {item["key"]: item["type"] for item in settings.describe()}
        assert kinds["screen.enabled"] == "bool"
        assert kinds["screen.interval"] == "float"
        # 模型改成「选 AstrBot 提供商」后，只留两个下拉键
        assert kinds["llm.chat_provider"] == "str"
        assert kinds["vision.provider"] == "str"

        # 识别和语音模型只保留当前选择链，不保留旧字段。
        for key in ("asr.provider", "desktop.stt_provider", "voice.direct_base",
                    "voice.direct_key", "voice.direct_model"):
            assert key not in settings.SCHEMA, key
        assert not any(key.startswith(("account.tencent_", "account.xunfei_",
                                       "account.doubao_")) for key in settings.SCHEMA)

        # 直播软件路径：默认空，能存能读（没配时按钮会提示去设置）
        assert settings.get("path.douyin_app") == ""
        assert settings.get("path.bilibili_app") == ""
        settings.set("path.douyin_app", r"C:\app\live.exe")
        assert settings.get("path.douyin_app") == r"C:\app\live.exe"

        print("PASS 设置注册表：默认值/写读/类型纠正/未注册键/描述清单/识别方案下拉")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
