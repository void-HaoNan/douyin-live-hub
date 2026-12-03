"""设置保存写日志时密钥必须打码（2026-11-09：识图 key、网易云 cookie 明文进了 console.log）。

判定只认 SCHEMA 的 secret 标记，所以这里除了验证打码本身，还要盯住源码里
「把裸值打进日志」的那一行不许复活——那是这次泄漏的真正入口。
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import settings

SECRET_SAMPLE = "sk-live-should-never-appear-0123456789abcdef"


def main() -> int:
    secrets = [key for key, spec in settings.SCHEMA.items() if spec.get("secret")]
    if len(secrets) < 2:
        print(f"失败：只找到 {len(secrets)} 个密钥项，secret 标记丢了？")
        return 1

    for key in secrets:
        shown = settings.log_value(key, SECRET_SAMPLE)
        if SECRET_SAMPLE in shown or "sk-live" in shown:
            print(f"失败：{key} 的明文漏进了日志值：{shown}")
            return 1
        if shown != "已设置":
            print(f"失败：{key} 已填值时应该写「已设置」，实际 {shown!r}")
            return 1
        if settings.log_value(key, "") != "未设置":
            print(f"失败：{key} 空值应该写「未设置」")
            return 1
        if settings.log_value(key, "   ") != "未设置":
            print(f"失败：{key} 全是空白也该算「未设置」")
            return 1

    # 普通项照旧要能看出值，否则用户排查问题少一条线索
    plain = [key for key, spec in settings.SCHEMA.items() if not spec.get("secret")]
    for key in plain[:10]:
        spec = settings.SCHEMA[key]
        value = {bool: True, int: 3, float: 1.5, str: "abc"}[spec["type"]]
        if settings.log_value(key, value) != str(value):
            print(f"失败：普通项 {key} 被误打码，日志就看不出改了什么")
            return 1

    # 未注册的键（历史遗留/一次性导入）不许抛异常，也不能当密钥
    if settings.log_value("legacy.unknown", "x") != "x":
        print("失败：未注册的键处理不对")
        return 1

    # 源码入口：保存时必须是打码后的值
    console = os.path.join(ROOT, "console_settings.py")
    with open(console, "r", encoding="utf-8") as handle:
        source = handle.read()
    if 'log_action(f"设置 {key}={value}"' in source:
        print("失败：控制台.py 又把裸值打进日志了")
        return 1
    if "settings.log_value(key," not in source:
        print("失败：console_settings.py 没走 settings.log_value 打码")
        return 1

    print(f"PASS 密钥打码：{len(secrets)} 个密钥项只写「已设置」，普通项照旧，源码入口已收口")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
