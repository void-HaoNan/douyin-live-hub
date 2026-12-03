"""直连语音工具（lib/tools.py）的纯逻辑测试：不需要网络。

解析器和格式化器单独测，抓下来的 HTML/JSON 存成固定样例，跑多少次都一样。
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import tools

DDG_SAMPLE = """
<tr><td>&nbsp;&nbsp;&nbsp;</td><td>
<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fzh.stardewvalleywiki.com%2F%25E6%2598%25A5%25E5%25AD%25A3&amp;rut=abc" class='result-link'>春季 - Stardew Valley Wiki</a>
</td></tr>
<tr><td>&nbsp;&nbsp;&nbsp;</td><td class='result-snippet'>
<b>春季</b> 是游戏中的第一个 季节。 春季在 冬季 之后。
</td></tr>
<tr><td>&nbsp;&nbsp;&nbsp;</td><td>
<a rel="nofollow" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwiki.biligame.com%2Fstardewvalley%2Fcrops&amp;rut=def" class='result-link'>常规作物/春季作物</a>
</td></tr>
<tr><td>&nbsp;&nbsp;&nbsp;</td><td class='result-snippet'>
一种和胡萝卜很相似的春季块茎植物。
</td></tr>
"""

SONG_SAMPLE = [
    {"name": "晴天", "id": 1, "artists": [{"name": "周杰伦"}]},
    {"name": "晴天 (女声版)", "id": 2, "artists": [{"name": "GYBeat"}, {"name": "RyaVocal"}]},
]

STATE_SAMPLE = {
    "time": 930, "day": 15, "season": "spring", "weather": "rain",
    "location": "FarmHouse",
    "player": {"name": "HaoNan", "health": 100, "stamina": 157.3, "money": 1344},
}


def main() -> int:
    failures = []

    # 1) DDG 解析：标题、真实链接（uddg 解码）、摘要
    items = tools.parse_ddg_lite(DDG_SAMPLE, limit=3)
    if len(items) != 2:
        failures.append(f"应解析出 2 条，实际 {len(items)}")
    else:
        if items[0]["title"] != "春季 - Stardew Valley Wiki":
            failures.append(f"标题没解析对：{items[0]['title']!r}")
        if not items[0]["url"].startswith("https://zh.stardewvalleywiki.com/"):
            failures.append(f"链接没解出真实地址：{items[0]['url']!r}")
        if "季节" not in items[0]["snippet"]:
            failures.append(f"摘要没解析对：{items[0]['snippet']!r}")

    # 2) 联网结果的说话版：带序号、标题、摘要
    said = tools.format_web_items(items, "星露谷春季")
    if not said["ok"] or "1. 春季" not in said["text"]:
        failures.append(f"联网结果文案不对：{said['text']!r}")

    # 3) 查歌：歌名 + 歌手
    songs = tools.format_song_items(SONG_SAMPLE, "晴天")
    if not songs["ok"] or "晴天（周杰伦）" not in songs["text"]:
        failures.append(f"查歌文案不对：{songs['text']!r}")
    empty = tools.format_song_items([], "不存在的歌")
    if empty["ok"] or "没搜到" not in empty["text"]:
        failures.append(f"空结果文案不对：{empty['text']!r}")

    # 4) 游戏状态：季节/天气/地点翻中文，钱和体力带单位
    game = tools.format_game_state(STATE_SAMPLE)
    if not game["ok"]:
        failures.append("有状态却判成 ok=False")
    for needle in ("春季第15天", "09:30", "雨", "农舍", "金币 1344", "体力 157"):
        if needle not in game["text"]:
            failures.append(f"状态文案缺 {needle!r}：{game['text']!r}")
    if tools.format_game_state({})["ok"]:
        failures.append("空状态应判 ok=False")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 语音工具：DDG 解析（含 uddg 解码）/联网文案/查歌文案/游戏状态中文摘要")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
