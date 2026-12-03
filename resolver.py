"""音源解析兜底：翻唱插件的多音源路由不可用时，用酷狗 / 网易云直接解析。

正常路径是 song_bridge 调翻唱插件的 router.find_song / fetch_audio（网易云→酷狗→酷我→QQ音乐）；
插件不可用或找不到时，才落到这里：酷狗移动端接口（搜索 + playInfo 取直链）为主，本地网易云 API 为备，
下载好的本地文件再交给中间层，绕开它自己的取歌逻辑。另外按歌名解析出本地文件与元数据这条也在这里。

挑歌规则（尽量接近原唱）：
- 歌名完全一致 +100，包含 +70，差一个字 +55；
- 歌手对得上 +45；
- 伴奏 / DJ / Remix / 现场 / 翻唱 / 童声 / 片段 一律扣分，用户点名了才不扣；
- 时长不足 60 秒直接跳过。
"""

from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
SONG_DIR = os.path.join(HERE, "data", "songs")

BAD_WORDS = ("伴奏", "instrumental", "karaoke", "纯音乐", "dj", "remix", "翻唱", "cover",
             "童声", "片段", "铃声", "现场", "live", "演唱会", "音乐节", "合唱",
             "交响", "管弦", "演奏", "钢琴版", "吉他版", "八音盒", "竖琴", "古筝", "二胡",
             "symphony", "orchestra", "piano", "inst.", "纯享", "hi-res", "伴奏版")
UA = "Mozilla/5.0 (iPhone; CPU iPhone OS 13_2_3 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/13.0.3 Mobile/15E148 Safari/604.1"


def _get_json(url: str, timeout: float = 15.0):
    request = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "ignore"))


def _one_char_apart(a: str, b: str) -> bool:
    if abs(len(a) - len(b)) != 1:
        return False
    longer, shorter = (a, b) if len(a) > len(b) else (b, a)
    for index in range(len(longer)):
        if longer[:index] + longer[index + 1:] == shorter:
            return True
    return False


def score_candidate(name: str, artist: str, song: str, wanted_artist: str) -> int:
    score = 0
    plain = re.sub(r"[（(].*?[）)]", "", name).strip()
    if plain == song:
        score += 100
    elif song in name:
        score += 70
    elif _one_char_apart(plain, song):
        score += 55
    else:
        score -= 20

    text = f"{name} {artist}".lower()
    bad = [word for word in BAD_WORDS if word in text]
    if bad and not any(word in (wanted_artist or "").lower() for word in bad):
        score -= 45

    if wanted_artist and wanted_artist in artist:
        score += 45
    return score


def kugou_search(song: str, artist: str = "", pagesize: int = 15) -> list[dict]:
    keyword = f"{song} {artist}".strip()
    query = urllib.parse.quote(keyword)
    data = _get_json(
        "http://mobilecdn.kugou.com/api/v3/search/song"
        f"?format=json&keyword={query}&page=1&pagesize={pagesize}"
    )
    items = (data.get("data") or {}).get("info") or []
    result = []
    for item in items:
        result.append({
            "name": item.get("songname") or "",
            "artist": item.get("singername") or "",
            "hash": item.get("hash") or "",
            "duration": int(item.get("duration") or 0),
        })
    return result


def kugou_url(song_hash: str) -> str:
    if not song_hash:
        return ""
    data = _get_json("http://m.kugou.com/app/i/getSongInfo.php?cmd=playInfo&hash=" + urllib.parse.quote(song_hash))
    return str(data.get("url") or "").strip() if isinstance(data, dict) else ""


def _pick_candidates(rows: list, source: str, song: str, artist: str):
    """把平台搜索结果转成候选并挑歌；返回 (候选或 None, 状态)。

    中台的搜索结果里 duration 是**秒**，候选结构要毫秒：这里统一换算。
    """
    from lib import song_pick

    candidates = []
    for row in rows or []:
        item = dict(row)
        item["id"] = str(item.get("hash") or item.get("id") or "")
        item["duration_ms"] = int(item.get("duration") or 0) * 1000
        candidate = song_pick.candidate_from_dict(item, source)
        if candidate is not None:
            candidates.append(candidate)
    best, status, _stats = song_pick.pick_best_song(candidates, song, artist)
    return best, status


def netease_search(song: str, artist: str = "", limit: int = 15) -> list[dict]:
    base = "http://127.0.0.1:3003"
    query = urllib.parse.quote(f"{song} {artist}".strip())
    data = _get_json(f"{base}/cloudsearch?keywords={query}&limit={limit}")
    songs = (data.get("result") or {}).get("songs") or []
    result = []
    for item in songs:
        artists = "、".join(str(a.get("name") or "") for a in (item.get("ar") or []) if isinstance(a, dict))
        result.append({
            "name": item.get("name") or "",
            "artist": artists,
            "id": item.get("id"),
            "duration": int((item.get("dt") or 0) / 1000),
        })
    return result


def netease_url(song_id) -> str:
    if not song_id:
        return ""
    cookie = ""
    try:
        from lib import netease_auth

        cookie = netease_auth.cookie()
    except Exception:
        cookie = ""
    query = urllib.parse.urlencode({"id": song_id, "level": "exhigh", "cookie": cookie})
    data = _get_json(f"http://127.0.0.1:3003/song/url/v1?{query}")
    items = data.get("data") or []
    return str((items[0].get("url") if items else "") or "").strip()


def download(url: str, destination: str, timeout: float = 120.0) -> str:
    os.makedirs(os.path.dirname(destination), exist_ok=True)
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(request, timeout=timeout) as response, open(destination, "wb") as handle:
        while True:
            chunk = response.read(1 << 20)
            if not chunk:
                break
            handle.write(chunk)
    if os.path.getsize(destination) < 100 * 1024:
        raise RuntimeError("下载到的文件太小，可能被风控")
    return destination


BAD_VERSION_WORDS = ("改编", "伴奏", "纯音乐", "节拍", "拍子", "dj", "remix", "翻自", "片段", "剪辑", "铃声")


def _bad_version(name: str) -> bool:
    low = (name or "").lower()
    return any(w in low for w in BAD_VERSION_WORDS)


def resolve_detail(song: str, artist: str = ""):
    """返回 (本地路径, 命中信息)。命中信息带 hash 或 id，用来取同一版本的歌词。"""
    """返回本地音频路径。失败了抛异常，异常信息是给用户看的人话。"""
    safe_name = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", f"{song}_{artist}".strip())[:80] or "song"
    destination = os.path.join(SONG_DIR, safe_name + ".mp3")

    # 1) 酷狗：先用 song_pick 打分挑一首（确认不了就不硬塞），再取直链
    try:
        best, status = _pick_candidates(kugou_search(song, artist), "kugou", song, artist)
        if best is not None:
            link = kugou_url(best.id)
            if link:
                download(link, destination)
                print(f"[resolve] 酷狗命中：{best.name} / {best.artists}"
                      f"（得分 {best.score:.0f}）", flush=True)
                return destination, {"source": "kugou", "hash": best.id,
                                     "name": best.name, "artist": best.artists,
                                     "score": round(best.score, 1)}
            print("[resolve] 酷狗挑中了但没拿到直链，换下一个音源", flush=True)
        else:
            from lib import song_pick

            print(f"[resolve] 酷狗未命中（{status}）：{song_pick.status_text(status, song)}", flush=True)
    except Exception as error:
        print(f"[resolve] 酷狗失败：{str(error)[:100]}", flush=True)

    # 2) 网易云本地 API 兜底：同样先打分挑一首
    try:
        best, status = _pick_candidates(netease_search(song, artist), "netease", song, artist)
        if best is not None:
            link = netease_url(best.id)
            if link:
                download(link, destination)
                print(f"[resolve] 网易云命中：{best.name} / {best.artists}"
                      f"（得分 {best.score:.0f}）", flush=True)
                return destination, {"source": "netease", "id": best.id,
                                     "name": best.name, "artist": best.artists,
                                     "score": round(best.score, 1)}
            print("[resolve] 网易云挑中了但没拿到直链", flush=True)
        else:
            from lib import song_pick

            print(f"[resolve] 网易云未命中（{status}）：{song_pick.status_text(status, song)}", flush=True)
    except Exception as error:
        print(f"[resolve] 网易云失败：{str(error)[:100]}", flush=True)

    raise RuntimeError(f"找不到能播的《{song}》，换一首或点名歌手试试")

def resolve(song: str, artist: str = "") -> str:
    path, _meta = resolve_detail(song, artist)
    return path
