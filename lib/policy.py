"""气泡策略：优先级、显示时长，全系统只认这一份。

优先级：主播对话 6 > 礼物感谢 5 > 点歌结果 4 > 观众弹幕 3 > 解说/互动 2 > 欢迎 1 > 系统 0。
时长按字数放大，但有上限，避免长句挂一整天。
"""

BUBBLE_HOST = 6      # 主播对话：最高，立刻顶
BUBBLE_GIFT = 5      # 礼物感谢：仅次于主播
BUBBLE_REQUEST = 4   # 点歌结果/排队提示
BUBBLE_VIEWER = 3    # 普通观众弹幕（可合并）
BUBBLE_COMMENTARY = 2  # 游戏解说 / 空闲互动：不许盖住回复
BUBBLE_WELCOME = 1   # 欢迎
BUBBLE_SYSTEM = 0    # 系统状态

# 最短显示时间：刚出现就被人抢走，观众会觉得被无视
# 默认系数：最短 8 秒，每个字 320 毫秒，最长 60 秒
DEFAULT_BASE_MS = 8000
DEFAULT_PER_CHAR_MS = 320
DEFAULT_MAX_MS = 60000


def bubble_ttl(text: str, base_ms: int = DEFAULT_BASE_MS,
               per_char_ms: int = DEFAULT_PER_CHAR_MS,
               max_ms: int = DEFAULT_MAX_MS) -> int:
    """按字数算气泡显示时长，返回毫秒。"""
    length = len(str(text or ""))
    value = length * per_char_ms
    return max(base_ms, min(max_ms, value))


def speech_ttl(text: str, per_char_ms: int = 180, tail_ms: int = 900,
               min_ms: int = 3000, max_ms: int = DEFAULT_MAX_MS) -> int:
    """按语速估算这句话念完要多久，气泡跟语音对齐，说完停一会儿就收。"""
    length = len(str(text or ""))
    value = length * per_char_ms + tail_ms
    return max(min_ms, min(max_ms, value))


