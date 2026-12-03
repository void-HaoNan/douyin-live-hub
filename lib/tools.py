"""直连语音能调的本机工具：游戏状态、查歌、联网搜索。

这些能力的数据和密钥都在本机，统一由中台出接口，插件只发 HTTP：
    GET /tools/game            当前游戏状态（星露谷）
    GET /tools/song?q=晴天      查歌（网易云接口）
    GET /tools/web?q=星露谷春季  联网搜索（DuckDuckGo lite）

每个函数都返回 {"ok": bool, "text": 给模型读的一两行, ...}：
模型要的是能说出口的话，不是 JSON，所以这里顺手把结果压成中文短句。
纯格式化/解析部分和网络分开，方便测试。
"""
from __future__ import annotations

import json
import re
import urllib.parse
import urllib.request

import config

UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}
SEASON_CN = {"spring": "春季", "summer": "夏季", "fall": "秋季", "autumn": "秋季",
             "winter": "冬季"}
WEATHER_CN = {"sunny": "晴", "rain": "雨", "storm": "雷雨", "snow": "雪",
              "windy": "大风", "green_rain": "绿雨", "festival": "节日"}
LOCATION_CN = {"FarmHouse": "农舍", "Farm": "农场", "Town": "镇上", "Mine": "矿洞",
               "Beach": "海滩", "Forest": "森林", "Saloon": "酒吧", "SeedShop": "杂货店",
               "Mountain": "山上", "BusStop": "公交站"}


def _clock(minutes) -> str:
    minutes = int(minutes or 0) % 2400
    return f"{minutes // 100:02d}:{minutes % 100:02d}"


# ---------- 游戏状态 ----------
def format_game_state(state: dict) -> dict:
    """把星露谷那帧状态说成人话；读不到就说没在玩。"""
    if not state:
        return {"ok": False, "text": "现在没在玩能读状态的游戏"}
    player = state.get("player") or {}
    season = SEASON_CN.get(str(state.get("season") or "").lower(), "")
    weather = WEATHER_CN.get(str(state.get("weather") or "").lower(), "")
    where = LOCATION_CN.get(str(state.get("location") or ""), state.get("location") or "")
    bits = [f"{season}第{state.get('day') or '?'}天 {_clock(state.get('time'))}",
            weather, where]
    money = player.get("money")
    if money not in (None, ""):
        bits.append(f"金币 {int(money)}")
    for label, key in (("体力", "stamina"), ("血", "health")):
        value = player.get(key)
        if value not in (None, ""):
            bits.append(f"{label} {round(float(value))}")
    return {"ok": True, "text": "，".join(bit for bit in bits if bit), "state": state}


def game_state() -> dict:
    try:
        from lib import stardew_bridge
    except Exception as error:  # noqa: BLE001 - 模块坏了也当没在玩
        return {"ok": False, "text": f"游戏状态读不到：{str(error)[:40]}"}
    try:
        state = stardew_bridge.read()
    except Exception:  # noqa: BLE001 - 没开游戏时读不到是正常情况
        state = None
    return format_game_state(state or {})


# ---------- 查歌 ----------
def format_song_items(songs: list, keyword: str = "") -> dict:
    """网易云搜索结果 → 「搜到：晴天（周杰伦）」这种。"""
    items = []
    for song in songs or []:
        artists = song.get("artists") or song.get("ar") or []
        names = [str(a.get("name") or "") for a in artists if isinstance(a, dict)]
        items.append({"name": str(song.get("name") or "").strip(),
                      "artist": "/".join(n for n in names[:2] if n),
                      "id": song.get("id")})
    items = [item for item in items if item["name"]]
    if not items:
        return {"ok": False, "items": [], "text": f"没搜到「{keyword}」这首歌"}
    listed = "；".join(f"{item['name']}（{item['artist']}）" if item["artist"] else item["name"]
                       for item in items[:3])
    return {"ok": True, "items": items, "text": f"搜到：{listed}"}


def song_search(keyword: str, limit: int = 3) -> dict:
    keyword = str(keyword or "").strip()
    if not keyword:
        return {"ok": False, "items": [], "text": "要查的歌名是空的"}
    base = str(config.load().get("netease_api") or "http://127.0.0.1:3003").rstrip("/")
    url = f"{base}/search?keywords={urllib.parse.quote(keyword)}&limit={int(limit)}"
    try:
        request = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(request, timeout=6) as response:
            data = json.loads(response.read().decode("utf-8", "ignore"))
    except Exception as error:  # noqa: BLE001 - 接口挂了就直说，别让模型瞎编
        return {"ok": False, "items": [], "text": f"查歌失败：{str(error)[:40]}"}
    songs = (data.get("result") or {}).get("songs") or []
    return format_song_items(songs, keyword)


# ---------- 联网搜索 ----------
def parse_ddg_lite(html: str, limit: int = 3) -> list:
    """解析 DuckDuckGo lite 的结果页。href 是跳转链接，真实地址在 uddg 参数里。"""
    text = html or ""
    titles = re.findall(r"class='result-link'[^>]*>(.*?)</a>", text, re.DOTALL)
    hrefs = re.findall(r"<a[^>]*href=\"([^\"]+)\"[^>]*class='result-link'", text, re.DOTALL)
    snippets = re.findall(r"class='result-snippet'>(.*?)</td>", text, re.DOTALL)
    items = []
    for index, title in enumerate(titles):
        raw_href = hrefs[index] if index < len(hrefs) else ""
        url = raw_href
        match = re.search(r"[?&]uddg=([^&]+)", raw_href)
        if match:
            url = urllib.parse.unquote(urllib.parse.unquote(match.group(1)))
        snippet = re.sub(r"<[^>]+>", " ", snippets[index]) if index < len(snippets) else ""
        items.append({"title": re.sub(r"<[^>]+>", "", title).strip(),
                      "url": str(url).strip(),
                      "snippet": re.sub(r"\s+", " ", snippet).strip()})
        if len(items) >= int(limit):
            break
    return items


def format_web_items(items: list, keyword: str = "") -> dict:
    if not items:
        return {"ok": False, "items": [], "text": f"没搜到「{keyword}」"}
    lines = []
    for index, item in enumerate(items[:3], 1):
        snippet = str(item.get("snippet") or "")[:90]
        lines.append(f"{index}. {item.get('title') or ''}：{snippet}")
    return {"ok": True, "items": items, "text": "\n".join(lines)}


def web_search(keyword: str, limit: int = 3) -> dict:
    keyword = str(keyword or "").strip()
    if not keyword:
        return {"ok": False, "items": [], "text": "要搜的内容是空的"}
    url = "https://lite.duckduckgo.com/lite/?q=" + urllib.parse.quote(keyword)
    last_error = ""
    for _attempt in range(1):        # 网络不通时别重试：重试只会把中台请求拖长
        try:
            request = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(request, timeout=8) as response:
                html = response.read().decode("utf-8", "ignore")
            return format_web_items(parse_ddg_lite(html, limit), keyword)
        except Exception as error:  # noqa: BLE001 - 联网失败要告诉模型，别装知道
            last_error = str(error)[:40]
    return {"ok": False, "items": [], "text": f"联网搜索失败：{last_error}"}
