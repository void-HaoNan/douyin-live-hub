"""服务优先级：谁先起、谁可以后起、播放链路等哪几个端口。

只有这一份表。启动脚本、控制台、守护要判断「先起谁」都读这里，别各处再写一遍。

排序依据（2026-11-08 定）：
1. 挡住播放的先起：中台（播放器宿主）+ 网易云（取歌/直链）＝ P0；
2. 数据入口其次：采集进程 P1（跟着控制台起，不占端口）；
3. 交互输入 P2：嵌入/记忆检索；麦克风走云端 API，不需要本地慢服务；
4. 慢服务 P3 后置并并行：语音合成、RVC、翻唱中间层（中间层还要等 RVC 就绪）；
5. 聊天 P4：AstrBot、SnowLuma；
6. 辅助 P5：桌宠、屏幕识别这类随时能起的东西。
"""
from __future__ import annotations

#: 「可播放」的门槛：这两个端口通了，点歌就能出声音
READY_PORTS = (8897, 3003)

#: 启动标题 → 优先级（数字越小越先起）
SERVICE_TIERS = {
    "中台8897": 0,
    "网易云3003": 0,
    "嵌入8899": 2,
    "RVC7897": 3,
    "中间层3333": 3,      # 依赖 RVC：RVC 就绪后才起
    "语音9880": 3,
    "AstrBot6186": 4,
    "SnowLuma5099": 4,
    # 守护必须最后起：它一起来就会自己拉起「缺的」服务，先起它会和控制台各拉一份
    # （2026-11-10 实测：同一时刻出现两份 RVC webui.py）
    "守护": 9,
}

#: 起得慢的服务：等播放链路就绪之后再开，别挡着用户点第一首歌
SLOW_TIER = 3


def tier_of(title: str) -> int:
    return int(SERVICE_TIERS.get(str(title), 5))


def split(tabs: list) -> tuple[list, list]:
    """按优先级把启动项分成「快」和「慢」两批，保持原顺序。"""
    fast, slow = [], []
    for tab in tabs:
        title = str(tab[0] if tab else "")
        (slow if tier_of(title) >= SLOW_TIER else fast).append(tab)
    return fast, slow


def ready(port_alive) -> bool:
    """调用方传自己的端口探测函数，避免这个模块反过来依赖网络实现。"""
    return all(port_alive(port) for port in READY_PORTS)
