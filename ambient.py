"""背景歌单：没人点歌的时候，自动接着放你选的网易云歌单。

状态存在 data/ambient.json，登录 cookie 存在 data/netease_login.json。
支持三种播放方式：random 随机、order 顺序、loop 循环。
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
import urllib.parse
import urllib.request

import playlist_engine as engine
import queue_svc as queue

HERE = os.path.dirname(os.path.abspath(__file__))
STATE_FILE = os.path.join(HERE, "data", "ambient.json")
LOGIN_FILE = os.path.join(HERE, "data", "netease_login.json")
NETEASE = "http://127.0.0.1:3003"

STATE = {
    "paused": False,"enabled": False, "playlist_id": "", "name": "", "songs": [], "index": 0,
         "playing": -1, "last": 0.0, "mode": "random", "played": [],
         # paused_by_exit：这次暂停是「退出控制台」顺手暂停的，下次启动要自动恢复；
         # 用户自己点「停背景歌单」不留这个标记，重启后保持停着（2026-11-10 加）
         "paused_by_exit": False,
         "pending": {}}
LOGIN = {"cookie": "", "uid": "", "nickname": ""}

#: 这次加载是不是自动恢复了「退出控制台」那次暂停（watch 里打一行，方便对日志）
_AUTO_RESUMED = False

#: 播放规则全在 playlist_engine（三模式 × 自然播完/手动下一首 × 切歌单）；
#: 这里只负责把它的状态和文件/接口对接。
_ENGINE = engine.new_state()


def _state_key() -> str:
    return str(STATE.get("playlist_id") or "")


def _sync_engine() -> None:
    """把文件/内存里的 STATE 灌进规则引擎（加载后、切歌单前调）。"""
    _ENGINE.update({
        "playlist_id": str(STATE.get("playlist_id") or ""),
        "name": str(STATE.get("name") or ""),
        "songs": [dict(song) for song in (STATE.get("songs") or [])],
        "mode": engine.normalize(STATE.get("mode")),
        "progress": dict(STATE.get("progress") or {}),
        "played": list(STATE.get("played") or []),
    })


def _sync_state() -> None:
    """把规则引擎的结果写回 STATE（落盘/接口读之前调）。"""
    STATE.update({
        "playlist_id": _ENGINE.get("playlist_id") or "",
        "name": _ENGINE.get("name") or "",
        "songs": _ENGINE.get("songs") or [],
        "mode": _ENGINE.get("mode") or engine.DEFAULT_MODE,
        "progress": _ENGINE.get("progress") or {},
        "played": _ENGINE.get("played") or [],
    })
    STATE["index"] = max(0, engine.current_index(_ENGINE))
    STATE["playing"] = engine.current_index(_ENGINE)


def load() -> None:
    for path, target in ((STATE_FILE, STATE), (LOGIN_FILE, LOGIN)):
        try:
            with open(path, "r", encoding="utf-8-sig") as handle:
                data = json.load(handle)
            if isinstance(data, dict):
                target.update({key: data.get(key, target[key]) for key in target})
        except Exception:
            pass
    if STATE.get("mode") not in ("random", "order", "loop"):
        STATE["mode"] = "random"
    fixed = []
    for item in STATE.get("songs") or []:
        if isinstance(item, dict) and item.get("id"):
            fixed.append(item)
        elif isinstance(item, str) and item.strip():
            fixed.append({"id": "", "name": item.strip(), "cover": ""})
    if fixed != STATE.get("songs"):
        STATE["songs"] = fixed
    # 旧文件只有 index/playing、没有 progress：把当前歌单的进度补上
    if not isinstance(STATE.get("progress"), dict):
        STATE["progress"] = {}
    pid = _state_key()
    if pid and pid not in STATE["progress"]:
        STATE["progress"][pid] = max(0, int(STATE.get("index") or 0))
    _sync_engine()
    # 2026-11-13 用户要求：启动时不自动恢复播放。
    # 上次是「退出时暂停」的也保持暂停，等用户自己点播放或重新打开歌单。
    global _AUTO_RESUMED
    _AUTO_RESUMED = False
    if STATE.get("enabled") and not STATE.get("paused"):
        STATE["paused"] = True
        STATE["paused_by_exit"] = False
        save()


def save() -> None:
    _sync_state()          # 落盘前把引擎里的进度/播放方式写回 STATE
    try:
        os.makedirs(os.path.dirname(STATE_FILE), exist_ok=True)
        with open(STATE_FILE, "w", encoding="utf-8") as handle:
            json.dump(STATE, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass


def save_login() -> None:
    try:
        with open(LOGIN_FILE, "w", encoding="utf-8") as handle:
            json.dump(LOGIN, handle, ensure_ascii=False, indent=2)
    except OSError:
        pass


def playlist_id(raw: str) -> str:
    text = (raw or "").strip()
    match = re.search(r"[?&]id=(\d+)", text)
    if match:
        return match.group(1)
    match = re.search(r"playlist/(\d+)", text)
    if match:
        return match.group(1)
    return text if text.isdigit() else ""


def _get(path: str, with_login: bool = True) -> dict:
    url = NETEASE + path
    headers = {}
    cookie = str(LOGIN.get("cookie") or "") if with_login else ""
    if cookie:
        headers["Cookie"] = cookie
        if "cookie=" not in path:
            url += ("&" if "?" in path else "?") + "cookie=" + urllib.parse.quote(cookie)
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(request, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))


def login(cookie: str) -> dict:
    """用浏览器里复制的整段 cookie 登录，能取到账号就算成功。

    失败时**恢复原来的登录状态**：以前这里直接把 LOGIN 清空，结果是
    用户粘了一段过期 cookie，反而把本来好用的登录弄没了，下次还得再粘一次。
    """
    cookie = (cookie or "").strip()
    if not cookie:
        return {"ok": False, "error": "cookie 是空的"}
    backup = dict(LOGIN)
    LOGIN.update({"cookie": cookie, "uid": "", "nickname": ""})
    try:
        data = _get("/user/account")
    except Exception as error:
        LOGIN.update(backup)
        return {"ok": False, "error": str(error)[:80]}
    profile = data.get("profile") or {}
    if not profile.get("userId"):
        LOGIN.update(backup)
        return {"ok": False, "error": "cookie 无效或已过期"}
    LOGIN["uid"] = str(profile.get("userId"))
    LOGIN["nickname"] = str(profile.get("nickname") or "")
    save_login()
    return {"ok": True, "uid": LOGIN["uid"], "nickname": LOGIN["nickname"]}


def sync_from_settings() -> bool:
    """把「设置 → 账号」里填的 MUSIC_U 真正用来登录。

    为什么需要这一步：设置里那份（settings.json 的 account.netease_cookie）和本模块
    自用的 netease_login.json 是两份东西，只有走过 /netease/login 才会写后者。
    用户按提示在设置里粘了 cookie，界面却一直显示「未登录」——保存了，但没生效。
    这里在查询状态时顺手补一次：cookie 变了才真去联网校验，没变就什么都不做。
    """
    try:
        from lib import settings

        cookie = str(settings.get("account.netease_cookie") or "").strip()
    except Exception:  # noqa: BLE001 - 设置读不到就别影响状态查询
        return False
    if not cookie or cookie == str(LOGIN.get("cookie") or ""):
        return False
    result = login(cookie)
    return bool(result.get("ok"))


def logout() -> dict:
    """退出网易云登录：内存、落盘、设置里的 cookie 一起清掉，回到匿名。

    以前设置页只有「粘贴 MUSIC_U」，没有退出入口，也没地方看当前登录的是谁——
    换号只能靠覆盖，换错了也看不出来（2026-11-11 用户反馈）。
    """
    LOGIN.update({"cookie": "", "uid": "", "nickname": ""})
    save_login()
    try:
        # 设置里那份也要清：lib.netease_auth 优先读 settings 的 cookie，
        # 只清 netease_login.json 的话播放链路还会拿旧 cookie 去解析。
        from lib import settings

        settings.set("account.netease_cookie", "")
    except Exception:  # noqa: BLE001, S110 - 设置清不掉也要先把内存登录态退掉
        pass
    return {"ok": True, "logged_in": False}


def login_status() -> dict:
    sync_from_settings()
    return {"ok": True, "logged_in": bool(LOGIN.get("uid")),
            "nickname": LOGIN.get("nickname") or "", "uid": LOGIN.get("uid") or ""}


def playlists() -> dict:
    if not LOGIN.get("uid"):
        return {"ok": False, "error": "还没登录", "items": []}
    try:
        data = _get(f"/user/playlist?uid={LOGIN['uid']}&limit=1000")
    except Exception as error:
        return {"ok": False, "error": str(error)[:80], "items": []}
    items = []
    for item in data.get("playlist") or []:
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        cover = str(item.get("coverImgUrl") or "")
        if cover:
            cover += "?param=80y80"
        items.append({"id": str(item.get("id")), "name": name,
                      "count": int(item.get("trackCount") or 0), "cover": cover})
    return {"ok": True, "items": items}


def preview(raw: str) -> dict:
    pid = playlist_id(raw)
    if not pid:
        return {"ok": False, "error": "链接或 id 不对"}
    try:
        detail = _get("/playlist/detail?id=" + pid)
        playlist = detail.get("playlist") or {}
        name = str(playlist.get("name") or "").strip()
        if not name:
            return {"ok": False, "error": "歌单不存在或不是公开歌单"}
        return {"ok": True, "id": pid, "name": name, "count": int(playlist.get("trackCount") or 0)}
    except Exception as error:
        return {"ok": False, "error": str(error)[:80]}


def _songs(pid: str) -> list[dict]:
    """返回 [{id, name, cover}]；按 trackIds 分六路并发查，几千首也快。"""
    ids: list[str] = []
    try:
        detail = _get("/playlist/detail?id=" + pid)
        playlist = detail.get("playlist") or {}
        ids = [str(item.get("id")) for item in (playlist.get("trackIds") or []) if item.get("id")]
    except Exception:
        ids = []
    songs: list[dict] = []
    if ids:
        import concurrent.futures

        def fetch(chunk):
            try:
                return _get("/song/detail?ids=" + ",".join(chunk))
            except Exception:
                return {}

        chunks = [ids[i:i + 500] for i in range(0, len(ids), 500)]
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            for data in pool.map(fetch, chunks):
                for item in data.get("songs") or []:
                    name = str(item.get("name") or "").strip()
                    if not (name and item.get("id")):
                        continue
                    cover = str(((item.get("al") or {}).get("picUrl")) or "")
                    if cover:
                        cover += "?param=80y80"
                    songs.append({"id": str(item["id"]), "name": name, "cover": cover})
        return songs
    offset = 0
    while offset < 20000:
        data = _get(f"/playlist/track/all?id={pid}&limit=1000&offset={offset}")
        batch = data.get("songs") or []
        if not batch:
            break
        for item in batch:
            name = str(item.get("name") or "").strip()
            if name and item.get("id"):
                songs.append({"id": str(item["id"]), "name": name, "cover": ""})
        if len(batch) < 1000:
            break
        offset += 1000
    return songs


def apply(enabled: bool | None = None, playlist: str | None = None,
          mode: str | None = None) -> dict:
    if playlist is not None:
        info = preview(playlist)
        if not info.get("ok"):
            return {"ok": False, "error": info.get("error") or "歌单读取失败"}
        # 换歌单：播放方式不变，进度用这个歌单自己上次的位置（没有就是第一首）
        _sync_engine()
        engine.switch_playlist(_ENGINE, info["id"], info["name"], _songs(info["id"]))
        _sync_state()
    if mode is not None:
        if mode not in ("random", "order", "loop"):
            return {"ok": False, "error": "播放方式只支持 random / order / loop"}
        # 切播放方式：以「正在放的这首」为基准（拿不到就保持原进度），
        # 切到随机时把当前这首记进本轮已播，避免下一首又抽到它
        _sync_engine()
        engine.set_mode(_ENGINE, mode, current=_playing_index())
        _sync_state()
    if enabled is not None:
        STATE["enabled"] = bool(enabled)
        if not enabled:
            # 关掉歌单：正在放的如果是它排的歌，就顺手停掉。
            # 以前只停「自动排队」，当前这首继续放，用户会以为开关没生效（2026-11-08 验收发现）。
            # 放在服务端做最可靠：界面、脚本、插件走同一个入口，不必各自补一遍。
            try:
                import queue_svc

                with queue_svc._lock:
                    current = queue_svc._current or {}
                if str(current.get("source") or "") == "ambient":
                    queue_svc.stop_playback()
            except Exception as error:  # noqa: BLE001 - 停不下来不影响开关本身落盘
                print("[ambient] 关闭歌单时停播失败：", error)
    save()
    return {"ok": True, "paused": bool(STATE.get("paused")),
            "enabled": STATE["enabled"], "name": STATE["name"],
            "count": len(STATE["songs"]), "playlist_id": STATE["playlist_id"],
            "mode": STATE["mode"]}


def _mark_playing() -> None:
    """用户明确要放歌了（点列表里的歌 / 点下一首）：把「启动待命」的暂停解除。

    1.5.31 起启动统一停成 paused，但手动在列表里选歌仍然能放一首。如果这时不清
    paused，会出两种现场：这首放完看护线程不补下一首；点「下一首」直接把当前歌
    杀掉，之后彻底没声——用户看到的是「播放器卡死」（2026-11-13 数字歌单实测）。
    """
    if STATE.get("paused"):
        STATE["paused"] = False
        STATE["paused_by_exit"] = False
        save()


def play_from(song_id: str = "", index: int = -1, playlist: str = "") -> dict:
    """主播在列表里选中一首：把歌单进度定位到它，返回这首，马上播。

    参考成熟音乐软件：点列表里的一首 = 立刻播这首，播放列表还是这个歌单，
    进度跳到这首；放完之后按当前播放方式继续（顺序往后、循环单曲、随机换）。
    playlist 传了别的歌单 id 时先切过去（跨歌单选中）。
    """
    _sync_engine()
    key = engine.normalize(_ENGINE.get("mode"))
    if playlist and str(playlist) != str(_ENGINE.get("playlist_id") or ""):
        info = preview(playlist)
        if not info.get("ok"):
            return {"ok": False, "error": info.get("error") or "歌单读取失败"}
        engine.switch_playlist(_ENGINE, info["id"], info["name"], _songs(info["id"]))
        _sync_state()
        save()
    songs = _ENGINE.get("songs") or []
    if not songs:
        return {"ok": False, "error": "还没有选歌单"}
    target = -1
    if index is not None and int(index) >= 0:
        target = int(index)
    elif song_id:
        sid = str(song_id)
        for i, song in enumerate(songs):
            if str(song.get("id") or "") == sid:
                target = i
                break
        if target < 0:
            for i, song in enumerate(songs):
                if str(song.get("name") or "") == sid:
                    target = i
                    break
    if not (0 <= target < len(songs)):
        return {"ok": False, "error": "这首歌不在当前歌单"}
    _ENGINE.setdefault("progress", {})[str(_ENGINE.get("playlist_id") or "")] = target
    if key == "random":
        _ENGINE["played"] = [str(songs[target].get("id") or songs[target].get("name") or "")]
    _sync_state()
    save()
    _mark_playing()          # 用户点了歌：解除待命暂停，这首放完要能继续
    return {"ok": True, "song": dict(songs[target]), "index": target,
            "playlist_id": str(_ENGINE.get("playlist_id") or "")}


def pause(printer=print, from_exit: bool = False) -> dict:
    """暂停背景歌单：不再自动排歌。

    from_exit=True 是控制台「退出程序」那一套（只停直播行为，服务留着）：
    这种暂停要在下次启动时自动恢复，否则用户每次冷启动都得手点一遍
    （2026-11-10 实测：控制台抢在中台起来之前发 resume，超时丢了，歌单就一直停着）。
    """
    STATE["paused"] = True
    STATE["paused_by_exit"] = bool(from_exit)
    save()
    try:
        import queue_svc

        queue_svc.stop_playback()
    except Exception as error:  # noqa: BLE001 - 停不下来也要把标记存上
        printer(f"[背景歌单] 暂停时停播失败：{error}")
    return {"ok": True, "paused": True}


def resume() -> dict:
    """恢复背景歌单：控制台启动时调用。"""
    STATE["paused"] = False
    STATE["paused_by_exit"] = False
    save()
    return {"ok": True, "paused": False}


def resume_after_exit() -> bool:
    """用户点「播放」时，把「退出时暂停」的背景歌单一起拉回来；返回有没有动过。

    1.5.31 起启动不自动播放（`load()` 不再恢复），控制台也不再补发 /ambient/resume。
    可退出程序时仍会 `/ambient/pause?from_exit=true`，于是背景歌单停着没人叫醒它：
    点一次播放只放一首，这首放完不再按顺序接下一首——现场看起来就是「顺序播放坏了」
    （2026-11-13 实测：`/ambient` 的 paused=true、paused_by_exit=true，/state 却在放歌）。

    这里只认「退出时暂停」这一种；用户自己按停的（paused_by_exit=False）不动，
    尊重手动选择。
    """
    if not STATE.get("paused") or not STATE.get("paused_by_exit"):
        return False
    resume()
    _WAKE.set()          # 叫醒 watch，立刻按顺序补下一首，不用等它下一拍
    return True


def status() -> dict:
    return {"ok": True, "paused": bool(STATE.get("paused")),
            "enabled": STATE["enabled"], "name": STATE["name"],
            "count": len(STATE["songs"]), "playlist_id": STATE["playlist_id"],
            "index": int(STATE["index"]), "mode": STATE["mode"],
            "logged_in": bool(LOGIN.get("uid")), "nickname": LOGIN.get("nickname") or ""}


def _idle() -> bool:
    if queue.player_playing():
        return False  # 正在放（包括回放和暂停）就先不插歌
    with queue._lock:
        return queue._current is None and not queue._queue


def _current_ambient_song() -> dict | None:
    """队列里正在放、且是背景歌单排进去的那首。"""
    try:
        with queue._lock:
            current = queue._current
        if not current or str(current.get("source") or "") != "ambient":
            return None
        return {"name": current.get("song") or "", "id": current.get("song_id") or "",
                "cover": ""}
    except Exception:
        return None


def _playing_index() -> int:
    """正在放到歌单里的第几首：优先问队列，问不到用上次提交记录。"""
    current = _current_ambient_song()
    songs = STATE["songs"]
    if current:
        name, sid = current.get("name"), str(current.get("id") or "")
        for i, song in enumerate(songs):
            if sid and str(song.get("id") or "") == sid:
                return i
            if name and song.get("name") == name:
                return i
    try:
        return int(STATE.get("playing") if STATE.get("playing") is not None else -1)
    except (TypeError, ValueError):
        return -1


def display_now() -> dict:
    """把「上次听到哪首」给界面显示用：没在播也让卡片有歌名，不是空白。"""
    songs = STATE.get("songs") or []
    index = STATE.get("playing")
    if isinstance(index, int) and 0 <= index < len(songs):
        song = songs[index]
        return {"song": str(song.get("name") or ""),
                "id": str(song.get("id") or ""),
                "artist": str(song.get("artist") or ""),
                "paused": True}
    return {}


def on_played(item: dict) -> None:
    """一首歌真的放完了：按规则进入下一首（顺序往后、循环原地、随机换一首）。

    注意：「下一首」跳过不算播完（queue 那边用 _SKIPPED 区分），不会走到这里；
    手动跳过的推进在 skip_current() 里做，避免同一次切换推两步。
    """
    song = {"name": str(item.get("song") or ""), "id": str(item.get("song_id") or "")}
    if not song["name"] and not song["id"]:
        return
    _sync_engine()
    current = engine.current_song(_ENGINE)
    if current:
        cur_id = str(current.get("id") or "")
        cur_name = str(current.get("name") or "")
        same = ((song["id"] and song["id"] == cur_id)
                or (song["name"] and song["name"] == cur_name))
        if not same:
            # 进度已经不在这一首上了（刚手动切过或重复通知）：不再重复推进
            save()
            return
    engine.advance(_ENGINE, natural=True)
    _sync_state()
    save()


def _song_id(song: dict) -> str:
    return str(song.get("id") or song.get("name") or "")


def peek_next() -> dict:
    """算出「下一首」是哪个，但不改状态（只用于预取音频缓存）。

    随机模式下预取到的可能和真播的不是同一首（随机本来就不保证），
    这里只当缓存加速，不再用 pending 强制对齐。
    """
    _sync_engine()
    songs = _ENGINE.get("songs") or []
    if not songs:
        return {}
    index = engine.peek(_ENGINE)
    if not (0 <= index < len(songs)):
        return {}
    return dict(songs[index])


SUPPRESS = {"until": 0.0}
#: 手动切歌/补播时用它叫醒 watch，不用每秒死等
_WAKE = threading.Event()


def suppress(seconds: float = 20.0) -> None:
    """回放历史这类「手动点歌」期间，先别自动补歌，免得两边抢播放。

    2026-11-08 实测：回放上一首时先 stop 再起播，中间有几百毫秒「空档」，
    背景歌单一看到空闲就补了一首新的，结果回放还没出声就被覆盖。
    """
    SUPPRESS["until"] = time.time() + max(1.0, float(seconds))


def previous_song() -> dict:
    """「上一首」：按列表位置退一首（三种模式都一样，参考 lx-music 的 playPrev）。

    以前是从播放历史里挑，历史里存着很早以前测试点的日语歌，一点就蹦出来、
    还得现场按名字搜音源，界面像卡死（2026-11-10 用户反馈）。
    """
    _sync_engine()
    row = engine.previous(_ENGINE)
    if not row:
        return {}
    _sync_state()
    save()
    return dict(row.get("song") or {})

def current_pick() -> dict:
    """按当前游标取「现在该放的那首」（点下一首后立刻起播用）。

    只读：不动进度、不提交队列。调用方拿到它直接交给播放器，
    省掉「等看护线程醒来」那几秒空档。
    """
    _sync_engine()
    return dict(engine.current_song(_ENGINE) or {})


def skip_current() -> None:
    """用户点了「下一首」：按规则走一步。

    - 顺序：往后一首（到末尾回第一首）；
    - 循环：不动（严格单曲循环，用户 2026-11-10 定）；
    - 随机：换一首这一轮没播过的。
    """
    _sync_engine()
    engine.advance(_ENGINE, natural=False)
    _sync_state()
    # 用户点了「下一首」就是想听下一首：待命暂停要一起解除，否则杀完当前这首
    # 看护线程不补歌，直接静音（2026-11-13 数字歌单实测）。
    _mark_playing()

    def _fill() -> None:
        """立刻补下一首；杀进程要一点时间，等它彻底空下来再排。"""
        for _ in range(20):          # 最多等 5 秒
            if _queue_next_now(tag="下一首", require_idle=False):
                return
            time.sleep(0.25)

    threading.Thread(target=_fill, daemon=True, name="ambient-fill").start()
    # 手动切歌是明确意图，把「两首之间至少隔 10 秒」的防抖清零，
    # 否则点完下一首要干等最多十秒才出声（2026-11-08 实测间隔正好 11 秒）
    try:
        STATE["last"] = 0.0
        save()
    except Exception as error:  # noqa: BLE001 - 存不下来也不影响这次切歌
        print("[ambient] 清防抖失败：", error)
    # 立刻叫醒 watch 去补歌，不用等它下一秒醒来
    _WAKE.set()


def _next_song(mark: bool = True) -> dict:
    """取「当前该放的那首」：规则在 playlist_engine，这里只负责起播前的准备。

    自然播完的推进在 on_played，手动下一首的推进在 skip_current；
    watch 每次醒来只问「现在该放哪首」，不自己再推游标（以前两边各推一步）。
    """
    _sync_engine()
    # 2026-11-12：避开刚拿不到直链的歌。以前跳过之后立刻又选它，
    # 计数归零、无限重试，表现为播放器卡死（用户实测）。
    for _ in range(30):
        song = engine.current_song(_ENGINE)
        if not song:
            return {}
        if queue.recently_failed(str(song.get("name") or ""), str(song.get("id") or "")):
            engine.mark_started(_ENGINE)     # 失败曲目：跳过，继续看下一首
            _sync_state()
            continue
        if mark:
            engine.mark_started(_ENGINE)     # 随机模式记进本轮已播
            _sync_state()
        return song
    return {}


def _mark_started(song: dict) -> None:
    """真排上之后才推进游标。

    2026-11-12 实测：歌单每秒都在问「下一首」，而点歌被去重挡住（歌正在等直链重试），
    以前无论排没排上都 mark_started，几十秒就把游标推走几十首。
    """
    if not song:
        return
    engine.mark_started(_ENGINE)
    _sync_state()


def _queue_next_now(printer=print, tag: str = "补歌", require_idle: bool = True) -> bool:
    """立刻按当前游标排一首：不经过 watch 的 1 秒节流和 1.5 秒防抖。

    手动点「下一首」时用。以前只 set 一下 _WAKE 让看护线程去补，实测要等
    5 秒以上才出声，中间还是静音，用户看到的就是「卡住」（2026-11-13 数字歌单实测）。
    调用方负责已经确认过「不是暂停状态」（这里只再校一遍，不改状态）。
    """
    try:
        if STATE.get("paused") or not STATE["enabled"] or not STATE["songs"]:
            return False
        if require_idle and not _idle():
            return False
        song = _next_song()
        if not song:
            return False
        result = queue.submit(song.get("name") or "", "背景歌单", "ambient", -100, "original",
                              song_id=song.get("id") or "")
        if isinstance(result, dict) and result.get("duplicate"):
            return False
        STATE["last"] = time.time()
        save()
        _mark_started(song)
        printer(f"[背景歌单] {tag}：{song.get('name')}")
        return True
    except Exception as error:
        printer(f"[背景歌单] {tag}失败：{error}")
        return False


def kick(printer=print) -> bool:
    """启动时用：上次没恢复成，就立刻排一首背景歌，别干等 watch 的节流。"""
    load()
    return _queue_next_now(printer, tag="启动补播")


def watch(printer=print) -> None:
    load()
    printer(f"[背景歌单] 已加载：{STATE['name'] or '未选择'}（{'开' if STATE['enabled'] else '关'}，{STATE['mode']}）")
    if _AUTO_RESUMED:
        printer("[背景歌单] 上次是退出控制台时暂停的，这次自动恢复播放")
    while True:
        # 用事件唤醒，别每秒死等：手动切歌时 set 一下，立刻补歌
        _WAKE.wait(1.0)
        _WAKE.clear()
        try:
            if STATE.get("paused"):
                continue
            if time.time() < SUPPRESS["until"]:
                continue
            if not STATE["enabled"] or not STATE["songs"]:
                continue
            # 防抖只用来挡住「同一秒内反复补歌」，不能当成节流：
            # 以前是 10 秒，几秒钟的短歌播完得干等十来秒，听着就是「自然切歌很慢」
            # （2026-11-10 用户反馈；手动切歌走 _WAKE 所以显得快）。
            if time.time() - float(STATE["last"] or 0) < 1.5:
                continue
            if not _idle():
                continue
            # mark=False：先不推进游标，等确认排上了再推（排不上就别把歌单跑飞）
            song = _next_song(mark=False)
            if not song:
                continue
            result = queue.submit(song.get("name") or "", "背景歌单", "ambient", -100, "original",
                                 song_id=song.get("id") or "")
            if isinstance(result, dict) and result.get("duplicate"):
                # 没真排上（这首正在等直链重试/已在队列）：不推进游标，过一会儿再看
                continue
            STATE["last"] = time.time()
            save()
            _mark_started(song)
            printer(f"[背景歌单] 自动播放：{song.get('name')}")
        except Exception as error:
            printer(f"[背景歌单] 自动播放失败：{error}")


# 导入即加载：登录状态和歌单状态必须在别人问「登录了吗」之前就在内存里。
# 以前只在 watch()/kick() 里 load()，而中台起后台线程的顺序不保证，
# 谁先问谁就拿到空状态——表现就是「cookie 明明存着，界面一直未登录，
# 每次都要重新粘」（2026-11-06 定位）。
load()
