"""异步下歌桥：直接调用翻唱插件公开的搜索/下载能力，不改插件源码。

插件位置可通过环境变量 CHORUS_PLUGIN_DIR 覆盖，默认从 data/plugins 下找。
失败时返回错误，由上层决定是否回退。
"""

from __future__ import annotations

import importlib.util
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "data", "songs_plugin")
PLUGIN_DIR = os.environ.get("CHORUS_PLUGIN_DIR") or os.path.join(
    os.path.expanduser("~"), "data", "plugins", "astrbot_plugin_chorus_cover")


def _load_module(name: str, path: str):
    """按包名导入插件模块，相对导入才不会断。"""
    plugins_root = os.path.dirname(PLUGIN_DIR)
    if plugins_root not in sys.path:
        sys.path.insert(0, plugins_root)
    package = os.path.basename(PLUGIN_DIR)
    return importlib.import_module(package + "." + name)


def _netease_cookie() -> str:
    """登录态只有一个来源：lib.netease_auth（config.json → netease_login.json 回退）。

    以前只读 config.json，纯净部署没有这个文件就恒为空，等于匿名去要高音质直链，
    大量歌返回 url: null（2026-11-11 用户实装踩到）。
    """
    try:
        from lib import netease_auth

        return netease_auth.cookie()
    except Exception:
        return ""


import config
NETEASE_API = config.load().get("netease_api", "http://127.0.0.1:3003")
NETEASE_DIR = os.path.join(HERE, "data", "songs_netease")
RESOLVED_ID = {}  # 歌名 -> 这次实际用的网易云 id，歌词按同一个 id 取

# 音源顺序：网易云优先，其次 QQ 音乐，再其他（2026-11-01 按用户要求调整）。
# 网易云有原唱就直接用它；没有（全是翻唱）才往下走，酷狗经常拿不到直链，酷我垫底。
SOURCE_ORDER = ("netease", "qqmusic", "kugou", "kuwo")


def _netease_cookie_value() -> str:
    return _netease_cookie()


# 版本词：出现在歌名/歌手/专辑里都说明「不是原唱」
VERSION_BAD = ("翻唱", "原唱", "cover", "伴奏", "纯音乐", "钢琴", "轻音乐", "女声", "男声",
               "童声", "深情", "治愈", "dj", "remix", "现场", "live", "史诗版", "氛围版",
               "混音", "片段", "铃声", "karaoke", "instrumental", "纯享")


def _artists_of(item: dict) -> str:
    """网易云两代接口字段不一样：老的是 artists，新的是 ar，两个都认。"""
    names = []
    for key in ("artists", "ar"):
        for artist in item.get(key) or []:
            if isinstance(artist, dict) and artist.get("name"):
                names.append(str(artist["name"]))
    return "/".join(dict.fromkeys(names))


def _album_of(item: dict) -> str:
    for key in ("album", "al"):
        value = item.get(key)
        if isinstance(value, dict) and value.get("name"):
            return str(value["name"])
    return ""


def pick_best_candidate(items: list, song: str):
    """从搜索结果里挑最像原唱的一首，返回 (item, 分数)。

    以前只看歌名，歌手压根没解析（字段名用错），所以「安眠曲 / 钢琴曲」
    「暗号 / skiboyvv」这种翻唱、器乐版会以满分胜出。现在歌名、歌手、专辑
    三处都查版本词，原唱才拿得到高分。
    """
    import re as _re

    best, best_score = None, -1
    for item in items:
        if not isinstance(item, dict):
            continue
        raw = str(item.get("name") or "").strip()
        cleaned = _re.sub(r"[（(【\[].*?[)）】\]]", "", raw).strip()
        artists = _artists_of(item)
        album = _album_of(item)
        score = 0
        if cleaned == song:
            score += 60
        elif cleaned.startswith(song) or song in cleaned:
            score += 30
        if raw == song:
            score += 60
        lowered = " ".join((raw, artists, album)).lower()
        if any(word in lowered for word in VERSION_BAD):
            score -= 40
        if not artists:
            score -= 5
        try:
            score += int(float(item.get("pop") or 0)) // 20  # 同分时更红的优先
        except (TypeError, ValueError):
            pass
        if score > best_score:
            best, best_score = item, score
    return best, best_score


def _netease_fallback(song: str) -> dict:
    """插件不可用时，直接问独立的网易云服务要歌，不再用本地解析。"""
    import urllib.request

    try:
        import urllib.parse

        query = urllib.parse.quote(song)
        with urllib.request.urlopen(f"{NETEASE_API}/search?keywords={query}&limit=10", timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        items = (data.get("result") or {}).get("songs") or []
        if not items:
            return {"path": None, "source": "netease", "error": "网易云也没搜到"}
        best, best_score = pick_best_candidate(items, song)
        if not best or best_score < 30:
            return {"path": None, "source": "netease", "error": "网易云只搜到不相干的歌，不放"}
        song_id = best.get("id")
        try:
            from logger import get_logger
            get_logger("song").info(
                f"选歌：{best.get('name')} / {_artists_of(best) or '未知歌手'} / 专辑 {_album_of(best) or '无'}"
                f"（id={song_id} 分={best_score}）")
        except Exception:
            pass
        cookie = urllib.parse.quote(_netease_cookie_value())
        url_api = (f"{NETEASE_API}/song/url/v1?id={song_id}&level=exhigh&cookie={cookie}")
        with urllib.request.urlopen(url_api, timeout=10) as resp:
            detail = json.loads(resp.read().decode("utf-8", "ignore"))
        rows = detail.get("data") or []
        url = rows[0].get("url") if rows else None
        if not url:
            return {"path": None, "source": "netease", "error": "网易云没给直链（可能是会员歌）"}
        RESOLVED_ID.update({song: str(song_id)})
        os.makedirs(NETEASE_DIR, exist_ok=True)
        dest = os.path.join(NETEASE_DIR, f"{song_id}.mp3")
        if not os.path.isfile(dest) or os.path.getsize(dest) < 100000:
            urllib.request.urlretrieve(url, dest)
        if os.path.isfile(dest) and os.path.getsize(dest) > 100000:
            return {"path": dest, "source": "netease", "error": None, "id": str(song_id)}
        return {"path": None, "source": "netease", "error": "下载失败"}
    except Exception as error:
        return {"path": None, "source": "netease", "error": str(error)[:160]}


def astrbot_python() -> str:
    """AstrBot 的解释器路径（插件只能在这个解释器里 import）。

    优先环境变量 ASTRBOT_VENV_PYTHON，其次主包自带的 third_party 目录。
    """
    env = os.environ.get("ASTRBOT_VENV_PYTHON", "").strip()
    if env and os.path.isfile(env):
        return env
    candidate = os.path.join(HERE, "third_party", "AstrBot", "venv", "Scripts", "python.exe")
    return candidate if os.path.isfile(candidate) else ""


def fetch_chorus_audio(song: str, song_id: str = "", artist: str = "") -> dict:
    """取一首歌的原始音频：交给翻唱插件去拿（子进程用 AstrBot 的解释器跑）。

    中台不再自己搜歌/下载：插件的音源路由有四平台兜底（网易云 → QQ → 酷狗 → 酷我），
    「雨爱 司凤版」这种网易云只有伴奏的，插件会从酷狗拿到正版音源；
    中台自己那套只有网易云单源，实测 1 秒就失败。
    """
    import subprocess

    helper = os.path.join(HERE, "chorus_fetch.py")
    python = astrbot_python()
    if not python or not os.path.isfile(helper):
        return {"path": None, "error": f"找不到 AstrBot 解释器或取歌助手（{python or '无'}）"}
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    env = os.environ.copy()
    plugins_root = os.path.dirname(PLUGIN_DIR)
    if plugins_root:
        env["CHORUS_PLUGINS_DIR"] = plugins_root
    out_dir = os.path.join(HERE, "data", "songs_chorus")
    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError:
        pass
    try:
        proc = subprocess.run([python, "-X", "utf8", helper, str(song), out_dir, str(song_id), artist],
                              capture_output=True, timeout=240, creationflags=flags,
                              check=False, env=env)
    except Exception as error:  # noqa: BLE001 - 子进程起不来就退回原曲
        return {"path": None, "error": f"取歌子进程失败：{str(error)[:120]}"}
    output = (proc.stdout or b"").decode("utf-8", "ignore")
    for line in reversed(output.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                result = json.loads(line)
            except json.JSONDecodeError:
                continue
            path = str(result.get("path") or "")
            if path and os.path.isfile(path):
                return {"path": path, "platform": str(result.get("platform") or ""),
                        "title": str(result.get("title") or ""), "error": None}
            return {"path": None, "error": str(result.get("error") or "插件没给文件")}
    tail = (proc.stderr or b"").decode("utf-8", "ignore").strip()[-160:]
    return {"path": None, "error": f"取歌子进程没输出结果（{tail or '无 stderr'}）"}


def _ensure_plugin_env() -> None:
    """插件的模块要 import astrbot，而中台跑在系统 python 里，默认没有这个包。

    以前这一步没做，插件路径每次都抛 ModuleNotFoundError，静默回退到只查网易云，
    于是「多平台找原唱」根本没生效（2026-11-01 晴天、稻香全成了翻唱版）。

    2026-11-15 补：插件的 netease_fetch / source_router 只用到 ``astrbot.api.logger``，
    这台机的中台解释器里没有 AstrBot 包，靠 ASTRBOT_SITE_PACKAGES 也没找到。
    既然只缺一个 logger，就塞一个最小替身，别让整个多音源路由瘫掉
    （瘫掉的表现是「雨爱 司凤版」找不到原唱、翻唱秒失败，而 QQ 那条路能唱）。
    """
    extra = (os.environ.get("ASTRBOT_SITE_PACKAGES")
             or os.path.join(os.environ.get("APPDATA") or os.path.expanduser("~"),
                             "uv", "tools", "astrbot", "Lib", "site-packages"))
    if os.path.isdir(extra) and extra not in sys.path:
        sys.path.insert(0, extra)

    if "astrbot.api" in sys.modules:
        return
    try:
        import astrbot.api  # noqa: F401 - 机器上真有就不用替身
        has_real = True
    except ImportError:
        has_real = False
    if has_real:
        return
    import types

    from logger import get_logger

    module = types.ModuleType("astrbot.api")
    module.logger = get_logger("song_bridge.plugin")
    package = types.ModuleType("astrbot")
    package.api = module
    sys.modules.setdefault("astrbot", package)
    sys.modules["astrbot.api"] = module


async def resolve_song(song: str, mode: str = "original", artist: str = "",
                       song_id: str = "", platform: str = "") -> dict:
    """单曲下载走翻唱插件的多音源路由（网易云 → 酷狗 → 酷我 → QQ 音乐）。

    歌单（背景歌单）仍走网易云那套；只有单曲点歌需要跨平台，原唱覆盖面才够。
    带上原唱歌手时，网易云那堆翻唱会被判「没有能确认的版本」，自动去酷狗/酷我找正版。
    """
    _ensure_plugin_env()
    try:
        netease = _load_module("netease_fetch", os.path.join(PLUGIN_DIR, "netease_fetch.py"))
        router_mod = _load_module("source_router", os.path.join(PLUGIN_DIR, "source_router.py"))
    except Exception as error:
        fallback = _netease_fallback(song)
        fallback["error"] = "插件不可用，已回退网易云服务: " + str(error)[:120]
        return fallback

    try:
        fetcher = netease.NeteaseFetcher(cookie=_netease_cookie(),
                                         api_base="http://127.0.0.1:3003")
    except Exception as error:
        return {"path": None, "source": "plugin", "error": "初始化失败: " + str(error)[:160]}

    if song_id and platform in ("", "netease"):
        exact_id = str(song_id)
        path, reason, _trial = await fetcher.fetch_song(exact_id, OUT_DIR)
        if path:
            RESOLVED_ID[song] = exact_id
            return {"path": path, "source": "plugin", "error": None,
                    "id": exact_id, "media_id": exact_id, "platform": "netease", "artist": artist}
        return {"path": None, "source": "plugin", "error": reason or "指定歌曲 ID 下载失败",
                "id": exact_id, "media_id": exact_id, "platform": "netease", "artist": artist}

    router = None
    try:
        os.makedirs(OUT_DIR, exist_ok=True)
        try:
            router = router_mod.SourceRouter(netease_fetcher=fetcher, dest_dir=OUT_DIR,
                                             source_order=list(SOURCE_ORDER))
        except Exception as error:
            router = None
            from logger import get_logger
            get_logger("song_bridge").warning("音源路由起不来，退回网易云单源: %s", str(error)[:120])
        if router is not None:
            found, reason, _attempts = await router.find_song(song, artist)
            if not found:
                result = _netease_fallback(song)
                result["error"] = f"多平台都没匹配到（{reason[:80]}），已回退网易云: " + str(result.get("error") or "")
                return result
            if song_id and (str(getattr(found, "source", "") or "") != platform
                            or str(getattr(found, "id", "") or "") != str(song_id)):
                return {"path": None, "source": "plugin",
                        "error": "未找到指定平台与歌曲 ID 的精确版本",
                        "id": str(song_id), "media_id": str(song_id),
                        "platform": platform, "artist": artist}
            picked = await router.fetch_audio(found)
            candidate = getattr(picked, "candidate", None)
            platform = str(getattr(picked, "source", "") or "")
            media_id = str(getattr(candidate, "id", "") or "")
            if picked.path:
                # 音频可能来自酷我/QQ，但封面和歌词只有网易云有：拿歌名+歌手回网易云找同款，
                # 用什么 id 取封面歌词，就用它（否则会拿别首歌的封面，看着像"下载成翻唱版"）。
                art_id = media_id
                if platform and platform != "netease":
                    matched = await _netease_art_id(
                        fetcher, song, str(getattr(candidate, "artists", "") or artist))
                    # 网易云找不到同款就留空：宁可让上层按歌名重查，
                    # 也不能拿酷我的 id 去网易云查（那是另一首歌，封面歌词全错）
                    art_id = matched
                RESOLVED_ID[song] = art_id
                _log_pick(song, candidate, media_id, platform, art_id)
                return {"path": picked.path, "source": "plugin",
                        "error": None, "id": art_id,
                        "media_id": media_id, "platform": platform,
                        "artist": str(getattr(candidate, "artists", "") or artist)}
            return {"path": None, "source": "plugin",
                    "error": getattr(picked, "reason", "") or "下载失败", "id": media_id}
        # 路由器构造失败：至少按老办法只查网易云
        songs = await fetcher.search_songs(song, 10)
        best, _score = pick_best_candidate(songs, song)
        if not best:
            return {"path": None, "source": "plugin", "error": "插件没匹配到这首歌"}
        song_id = str(best.get("id") or best.get("song_id") or "")
        path, reason, _trial = await fetcher.fetch_song(song_id, OUT_DIR)
        if path:
            RESOLVED_ID[song] = song_id
            return {"path": path, "source": "plugin", "error": None, "id": song_id}
        return {"path": None, "source": "plugin", "error": reason or "下载失败", "id": song_id}
    except Exception as error:
        return {"path": None, "source": "plugin", "error": str(error)[:200]}
    finally:
        if router is not None:
            try:
                await router.close()
            except Exception:
                pass
        try:
            await fetcher.close()
        except Exception:
            pass


def fetch_media(song: str, artist: str = "", platform: str = "", media_id: str = "") -> dict:
    """封面+歌词统一走插件那套接口（media_info.fetch_media_info），中台只做缓存和解析。

    下载、搜索、取封面歌词这些事全部只维护插件一份，这里不重复实现。
    """
    _ensure_plugin_env()
    try:
        module = _load_module("media_info", os.path.join(PLUGIN_DIR, "media_info.py"))
    except Exception:
        return {"ok": False, "cover": b"", "lrc": "", "source": "", "error": "插件缺少 media_info"}
    try:
        return module.fetch_media_info(song, artist, platform, media_id)
    except Exception as error:
        return {"ok": False, "cover": b"", "lrc": "", "source": "",
                "error": f"{type(error).__name__}: {str(error)[:80]}"}


def _log_pick(song: str, candidate, song_id: str, platform: str, art_id: str = "") -> None:
    try:
        from logger import get_logger
        name = getattr(candidate, "name", "") or song
        artists = getattr(candidate, "artists", "") or "未知歌手"
        tail = f"封面歌词按网易云 id={art_id}" if art_id and art_id != song_id else ""
        get_logger("song").info(
            f"选歌：{name} / {artists}（平台 {platform or '?'} id={song_id}）{tail}")
    except Exception:
        pass


async def _netease_art_id(fetcher, song: str, artist: str = "") -> str:
    """音频来自别的平台时，回网易云找同名同歌手的那条，只用来取封面和歌词。

    找不到（或歌手对不上）就返回空串，宁可没有封面，也别贴一首别的歌的图。
    """
    artist = str(artist or "").strip()
    if not artist:
        return ""
    try:
        songs = await fetcher.search_songs(f"{song} {artist}", 10)
    except Exception:
        return ""
    for item in songs or []:
        name = str(item.get("name") or "")
        artists = _artists_of(item)
        if song in name and artist in artists:
            return str(item.get("id") or "")
    return ""


if __name__ == "__main__":
    import asyncio
    query = sys.argv[1] if len(sys.argv) > 1 else "晴天"
    print(asyncio.run(resolve_song(query)))

def resolved_id(song: str) -> str:
    """这次实际用的网易云 id；没解析过返回空串。"""
    return str(RESOLVED_ID.get(song) or "")


def resolve_stream(song: str, song_id: str = "") -> dict:
    """不下载，直接拿可播放的直链。有 song_id 就按 id 取，绝不去搜同名歌。"""
    if song_id:
        import urllib.parse
        import urllib.request
        try:
            cookie = urllib.parse.quote(_netease_cookie_value())
            url_api = f"{NETEASE_API}/song/url/v1?id={song_id}&level=exhigh&cookie={cookie}"
            with urllib.request.urlopen(url_api, timeout=10) as resp:
                detail = json.loads(resp.read().decode("utf-8", "ignore"))
            rows = detail.get("data") or []
            url = rows[0].get("url") if rows else None
            duration = 0.0
            try:
                with urllib.request.urlopen(f"{NETEASE_API}/song/detail?ids={song_id}", timeout=8) as resp:
                    info = json.loads(resp.read().decode("utf-8", "ignore"))
                detail_rows = info.get("songs") or []
                duration = float((detail_rows[0].get("duration") or detail_rows[0].get("dt") or 0)) / 1000.0
            except Exception:
                pass
            if url:
                RESOLVED_ID[str(song)] = str(song_id)
                return {"url": url, "duration": duration, "source": "netease-id", "error": None}
            return {"url": None, "duration": duration, "source": "netease-id",
                    "error": "这首没直链（可能下架或要会员）"}
        except Exception as error:
            return {"url": None, "duration": 0, "source": "netease-id", "error": str(error)[:120]}
    import urllib.request

    # 2026-11-15 实测：点歌「雨爱 司凤版」翻唱失败后走原曲兜底，用完整标题去搜网易云，
    # 结果全是「雨爱」，而匹配条件是「等于/以它开头/包含它」，三条都不成立 → 报「没搜到」，
    # 观众点了歌什么都没放。这里改成按几个候选词依次搜：原词 → 去掉「XX版」→ 第一个词。
    import re as _re

    _candidates = [song]
    _base = _re.sub(r"\s*[^\s]{1,8}版$", "", song).strip()
    if _base and _base != song:
        _candidates.append(_base)
    _first = song.split()[0].strip() if " " in song else ""
    if _first and _first not in _candidates:
        _candidates.append(_first)

    def _try_kugou(query_text: str):
        """酷狗兜底：失败只打一行，不影响继续试下一个候选词。"""
        try:
            sys.path.insert(0, HERE)
            import resolver

            for item in resolver.kugou_search(query_text)[:5]:
                url = resolver.kugou_url(item.get("hash") or "")
                if url:
                    return url
        except Exception as error:  # noqa: BLE001 - 酷狗只是兜底，失败继续
            print("酷狗兜底失败", str(error)[:60], flush=True)
        return None

    for _query_text in _candidates:
        try:
            query = urllib.parse.quote(_query_text)
            with urllib.request.urlopen(f"{NETEASE_API}/search?keywords={query}&limit=5", timeout=8) as resp:
                data = json.loads(resp.read().decode("utf-8", "ignore"))
            items = (data.get("result") or {}).get("songs") or []
        except Exception as error:
            return {"url": None, "duration": 0, "source": "netease", "error": str(error)[:120]}
        best = None
        for item in items:
            name = str(item.get("name") or "")
            cleaned = _re.sub(r"[（(【\[].*?[)）】\]]", "", name).strip()
            if (cleaned == _query_text or cleaned.startswith(_query_text)
                    or _query_text in cleaned):
                best = item
                if cleaned == _query_text:
                    break
        if not best:
            continue
        song_id = best.get("id")
        # 记住这次搜到的 id：/now 拿它给控制台取封面和歌词。
        # 以前不记，/now 的 id 是空的，控制台只能按歌名再搜一次，
        # 「雨爱 司凤版」这种就取到了别的版本（歌词/封面对不上）。
        if song_id:
            RESOLVED_ID[str(song)] = str(song_id)
        duration = float(best.get("duration") or 0) / 1000.0
        try:
            cookie = urllib.parse.quote(_netease_cookie_value())
            url_api = f"{NETEASE_API}/song/url/v1?id={song_id}&level=exhigh&cookie={cookie}"
            with urllib.request.urlopen(url_api, timeout=10) as resp:
                detail = json.loads(resp.read().decode("utf-8", "ignore"))
            rows = detail.get("data") or []
            url = rows[0].get("url") if rows else None
            if url:
                return {"url": url, "duration": duration, "source": "netease", "error": None}
        except Exception:
            pass
        _kugou_url = _try_kugou(_query_text)
        if _kugou_url:
            return {"url": _kugou_url, "duration": duration, "source": "kugou", "error": None}
        # 这轮没拿到，试下一个候选词（循环自然往下走）
    return {"url": None, "duration": 0, "source": "netease", "error": "没搜到"}
