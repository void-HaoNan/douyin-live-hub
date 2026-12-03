"""「每轮弹气泡」开关必须真的起作用。

2026-11-12 修：开关以前写成 `if source == "reply"`，而实际传进来的是平台名
（"douyin" / "bilibili"），条件永不成立 → 开关形同虚设。用户报的「挪到桌宠
设置没生效」就是这个，跟界面挪哪儿没关系。

这里锁住三件事：
1. 平台名（douyin/bilibili）当回复，受开关管；
2. 空 source 也当回复（接口没传 source 时的默认）；
3. commentary / idle 不算回复，开关关了也照弹。
"""
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bubble
from lib import settings


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="bubble-gate-") as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._cache["mtime"] = None
        settings._cache["data"] = {}
        bubble.BUBBLE = os.path.join(tmp, "say.txt")

        # 1. 开关关掉：回复类一律不弹
        settings.set("billing.bubble", False)
        for source in ("douyin", "bilibili", "reply", ""):
            assert bubble.show("你好", source=source) is False, f"{source!r} 应该被拦下"
        assert not os.path.exists(bubble.BUBBLE), "被拦下时不该写文件"

        # 2. 解说/闲话不算回复，开关关了也照弹
        assert bubble.show("解说一句", source="commentary") is True
        assert os.path.exists(bubble.BUBBLE)
        bubble.clear()

        # 3. 开关打开：回复类恢复
        settings.set("billing.bubble", True)
        for source in ("douyin", "bilibili", "reply", ""):
            assert bubble.show("你好", source=source) is True, f"{source!r} 应该能弹"
            bubble.clear()

        # 4. 分类函数本身的边界
        assert bubble.is_reply("douyin") is True
        assert bubble.is_reply("") is True
        assert bubble.is_reply("commentary") is False
        assert bubble.is_reply("IDLE") is False        # 大小写不敏感
        assert bubble.is_reply("  idle  ") is False    # 带空格也算

    print("test_bubble_gate OK")
    return 0


if __name__ == "__main__":
    sys.exit(main())
