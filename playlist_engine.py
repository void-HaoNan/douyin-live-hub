"""歌单播放引擎：播放方式全局唯一，歌单只记自己的进度。

用户 2026-11-10 定的规则（这就是唯一准绳，改规则先改这里）：

1. **播放方式是全局的一个设置**，切歌单不改变它。
2. **顺序**：按歌单列表一首首往后放，放到最后一首之后回到第一首继续。
3. **循环**：单曲循环，一直重复当前这首；手动点「下一首」也不换。
4. **随机**：一轮里不重复，一轮播完重新开始。
5. **切歌单**：每个歌单记住自己上次放到第几首，切回去接着放。
6. 自然播完和手动「下一首」分开算（被跳过不算播完）。

本模块只管「该放第几首」，不碰播放器、不联网、不读写文件，方便测试。
"""
from __future__ import annotations

import random

MODES = ("random", "order", "loop")
DEFAULT_MODE = "random"


def normalize(mode: str | None) -> str:
    return mode if mode in MODES else DEFAULT_MODE


def new_state() -> dict:
    """一份空状态：当前歌单、播放方式、每个歌单的进度、随机已播列表。"""
    return {"playlist_id": "", "name": "", "songs": [],
            "mode": DEFAULT_MODE, "progress": {}, "played": []}


def _song_id(song: dict) -> str:
    return str(song.get("id") or song.get("name") or "")


def current_index(state: dict) -> int:
    """当前歌单放到第几首：取它自己的进度，越界就回到 0。"""
    songs = state.get("songs") or []
    if not songs:
        return -1
    key = str(state.get("playlist_id") or "")
    try:
        index = int((state.get("progress") or {}).get(key, 0))
    except (TypeError, ValueError):
        index = 0
    if index < 0 or index >= len(songs):
        index = 0
    return index


def _random_index(state: dict, skip_id: str = "") -> int:
    """随机：从这一轮没播过的里挑；挑不到就重开一轮（只跳过当前这首）。"""
    songs = state.get("songs") or []
    played = {str(item) for item in (state.get("played") or [])}
    pool = [i for i, song in enumerate(songs)
            if _song_id(song) not in played and _song_id(song) != skip_id]
    if not pool:
        state["played"] = []
        pool = [i for i, song in enumerate(songs) if _song_id(song) != skip_id]
    if not pool:
        pool = list(range(len(songs)))
    return random.choice(pool)


def peek(state: dict, manual: bool = False) -> int:
    """算出「下一首」是第几首，但不改状态（预取用）。

    manual=True 是用户点了「下一首」：
    - 顺序：往后一首（到末尾回第一首）；
    - 循环：不动（原地继续，用户选了「不换」）；
    - 随机：换一首没播过的。
    natural=True（自然播完）的规则在 advance 里，这里只算 manual 或默认下一个。
    """
    songs = state.get("songs") or []
    if not songs:
        return -1
    mode = normalize(state.get("mode"))
    index = current_index(state)
    if mode == "loop":
        return index
    if mode == "order":
        return (index + 1) % len(songs)
    return _random_index(state, skip_id=_song_id(songs[index]) if manual else "")


def current_song(state: dict) -> dict:
    """当前该放的那首（起播用；不改状态）。"""
    songs = state.get("songs") or []
    index = current_index(state)
    return dict(songs[index]) if 0 <= index < len(songs) else {}


def mark_started(state: dict) -> None:
    """起播当前这首时调一次：随机模式把它记进本轮已播，避免下一首又抽中它。"""
    songs = state.get("songs") or []
    index = current_index(state)
    if not (0 <= index < len(songs)) or normalize(state.get("mode")) != "random":
        return
    song_id = _song_id(songs[index])
    played = [item for item in (state.get("played") or []) if item]
    if song_id not in played:
        played.append(song_id)
    state["played"] = played[-max(1, len(songs)):]


def advance(state: dict, natural: bool, preferred: int = -1) -> dict:
    """进入下一首：把进度写进这个歌单，返回 {"index", "song"}。

    - natural=True 表示自然播完：顺序往下、循环原地、随机换一首；
    - natural=False 表示用户点「下一首」：顺序往下、循环原地、随机换一首；
    - preferred>=0 时优先用它（预取已经选好的那首）。
    """
    songs = state.get("songs") or []
    if not songs:
        return {}
    mode = normalize(state.get("mode"))
    index = current_index(state)
    if mode == "loop":
        # 单曲循环：不管自动播完还是手动点「下一首」，都停在当前这首
        # （用户 2026-11-10 明确要的：循环下点下一首 = 这首从头再放一遍）
        target = index
    elif mode == "order":
        target = (index + 1) % len(songs)
    else:
        target = preferred if 0 <= preferred < len(songs) else _random_index(
            state, skip_id=_song_id(songs[index]))
    state.setdefault("progress", {})[str(state.get("playlist_id") or "")] = int(target)
    if mode == "random":
        played = [item for item in (state.get("played") or []) if item]
        played.append(_song_id(songs[target]))
        # 一轮最多记 len(songs) 条，多出来的从最早的丢
        state["played"] = played[-max(1, len(songs)):]
    return {"index": target, "song": dict(songs[target])}


def previous(state: dict) -> dict:
    """上一首：按列表位置退一首，开到第一首之后回最后一首。

    参考 lx-music 的 playPrev：listLoop / list 都是 `playerIndex == 0 ? length-1 : playerIndex-1`；
    singleLoop 手动点上一首也按列表退（它把 singleLoop 手动切成 listLoop）。
    所以三种模式下「上一首」都走列表位置，不再去翻历史（历史里有陈年测试歌）。
    """
    songs = state.get("songs") or []
    if not songs:
        return {}
    index = current_index(state)
    if normalize(state.get("mode")) == "loop":
        # 单曲循环下「上一首」也是这首从头再来，和「下一首」一致
        return {"index": index, "song": dict(songs[index])}
    target = (index - 1) % len(songs)
    state.setdefault("progress", {})[str(state.get("playlist_id") or "")] = target
    if normalize(state.get("mode")) == "random":
        song = songs[target]
        played = [item for item in (state.get("played") or []) if item]
        song_id = _song_id(song)
        if song_id in played:
            played.remove(song_id)
        state["played"] = played[-max(1, len(songs)):]
    return {"index": target, "song": dict(songs[target])}


def switch_playlist(state: dict, playlist_id: str, name: str, songs: list) -> None:
    """切歌单：播放方式不变，进度取这个歌单自己上次的位置（没有就是第 0 首）。"""
    state.update({"playlist_id": str(playlist_id or ""), "name": str(name or ""),
                  "songs": [dict(song) for song in (songs or [])], "played": []})


def set_mode(state: dict, mode: str, current: int = -1) -> None:
    """切播放方式：以「正在放的这首」为基准，别跳回旧位置。

    参考音乐软件：随机放了半天再切顺序，应该从当前这首往后接，而不是回到
    切随机之前停的位置（用户实测：随机在放《93》，切回顺序放成了《81》）。
    current 传正在放的这首在歌单里的下标；拿不到就保持原进度不动。
    """
    mode = normalize(mode)
    state["mode"] = mode
    songs = state.get("songs") or []
    key = str(state.get("playlist_id") or "")
    if 0 <= int(current or -1) < len(songs):
        state.setdefault("progress", {})[key] = int(current)
    state["played"] = []
    if mode == "random" and 0 <= int(current or -1) < len(songs):
        # 当前这首刚放完/正在放，别让下一首又随机到它
        song = songs[int(current)]
        state["played"] = [str(song.get("id") or song.get("name") or "")]


def snapshot(state: dict) -> dict:
    """给接口/界面看的一份汇总。"""
    index = current_index(state)
    songs = state.get("songs") or []
    return {"mode": normalize(state.get("mode")),
            "playlist_id": str(state.get("playlist_id") or ""),
            "name": str(state.get("name") or ""),
            "count": len(songs),
            "index": max(0, index),
            "song": str((songs[index] or {}).get("name") or "") if 0 <= index < len(songs) else "",
            "progress": dict(state.get("progress") or {})}
