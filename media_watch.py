"""读网易云客户端在放什么（窗口标题 + UIA 查播放状态），并取封面/歌词。

2026-11-12：原来的独立 HTTP 服务（8895）删了——没人启动它，中台是直接 import 这里的函数。
现在只用两种方式被调用：hub 里的 `watch()` 线程（读窗口），以及 hub 取封面歌词时直接调函数。
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import subprocess
import time
from PIL import Image

import config
from lib import apppaths
CFG = config.load()
HERE = os.path.dirname(os.path.abspath(__file__))
HELPER = os.path.join(HERE, "uia_helper.py")
PYTHON = os.environ.get("PYMSS_PYTHON") or apppaths.python_exe()
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

_state = {"title": "", "song": "", "artist": "", "playing": False, "updated": 0.0}


def _find_window():
    import psutil
    user32 = ctypes.windll.user32
    targets = set()
    try:
        for proc in psutil.process_iter(["pid", "name"]):
            if (proc.info.get("name") or "").lower() == "cloudmusic.exe":
                targets.add(proc.info["pid"])
    except Exception:
        return ""
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)
    def callback(hwnd, _lparam):
        pid = ctypes.c_ulong()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if pid.value not in targets:
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if buf.value and buf.value not in ("网易云音乐", "CloudMusic"):
                found.append(buf.value)
        return True

    user32.EnumWindows(callback, 0)
    return found[0] if found else ""


def _helper(action: str, timeout: float = 20.0) -> dict:
    try:
        proc = subprocess.run([PYTHON, "-X", "utf8", HELPER, action],
                              capture_output=True, timeout=timeout,
                              creationflags=NO_WINDOW)
        for line in proc.stdout.decode("utf-8", "ignore").splitlines():
            line = line.strip()
            if line.startswith("{"):
                return json.loads(line)
    except Exception:
        pass
    return {"ok": False}


def watch() -> None:
    last = ""
    last_state_check = 0.0
    while True:
        title = _find_window()
        if title != last:
            last = title
            song, _, artist = title.partition(" - ")
            _state.update({"title": title, "song": song.strip(), "artist": artist.strip(),
                           "updated": time.time()})
        if time.time() - last_state_check > 5:
            last_state_check = time.time()
            info = _helper("state", timeout=12)
            if info.get("ok"):
                _state["playing"] = bool(info.get("playing"))
        time.sleep(1)


def _parse_lyric_lines(text: str) -> list:
    """LRC 时间戳按十进制小数解析：.5 / .34 / .345 分别是 0.5 / 0.34 / 0.345 秒。

    原文、译文和插件 LRC 都走这一份；以前两条路一个除 1000、一个除 100，
    同一条 LRC 会得到两个时间，歌词越唱越偏。
    """
    lines = []
    for raw in (text or "").splitlines():
        m = re.match(r"\[(\d+):(\d+)(?:\.(\d+))?\](.*)", raw.strip())
        if not m:
            continue
        minute, second, frac, content = m.groups()
        content = content.strip()
        if not content:
            continue
        stamp = int(minute) * 60 + int(second)
        if frac:
            stamp += int(frac) / (10 ** len(frac))
        lines.append([round(stamp, 3), content])
    return lines


def _save_center_square(src: str, dest: str, size: int) -> None:
    """按网易云的做法：居中裁成正方形再缩放，不拉伸比例。"""

    img = Image.open(src).convert("RGB")
    w, h = img.size
    side = min(w, h)
    left = (w - side) // 2
    top = (h - side) // 2
    img.crop((left, top, left + side, top + side)).resize((size, size), Image.LANCZOS).save(dest)


def _art_and_lyrics(query: str) -> dict:
    import urllib.parse
    import urllib.request as req

    result = {"cover": "", "lines": []}
    try:
        url = ("http://127.0.0.1:3003/search?keywords=" + urllib.parse.quote(query)
               + "&type=1&limit=1")
        with req.urlopen(url, timeout=8) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore"))
        songs = (data.get("result") or {}).get("songs") or []
        if not songs:
            return result
        song = songs[0]
        song_id = song.get("id")
        cover_url = ((song.get("al") or {}).get("picUrl") or "")
        if not cover_url and song_id:
            with req.urlopen(f"http://127.0.0.1:3003/song/detail?ids={song_id}", timeout=8) as resp:
                detail = json.loads(resp.read().decode("utf-8", "ignore"))
            items = detail.get("songs") or []
            if items:
                cover_url = ((items[0].get("al") or {}).get("picUrl") or "")
        if cover_url:
            cache = os.path.join(HERE, "data", "covers")
            os.makedirs(cache, exist_ok=True)
            path = os.path.join(cache, f"{song_id}.png")
            if not os.path.isfile(path):
                with req.urlopen(cover_url, timeout=10) as resp:
                    raw = resp.read()
                tmp = path + ".jpg"
                with open(tmp, "wb") as fh:
                    fh.write(raw)
                _save_center_square(tmp, path, 600)
                os.remove(tmp)
            result["cover"] = path
        if song_id:
            with req.urlopen(f"http://127.0.0.1:3003/lyric?id={song_id}", timeout=8) as resp:
                payload = json.loads(resp.read().decode("utf-8", "ignore"))
            text = ((payload.get("lrc") or {}).get("lyric") or "")
            trans_text = ((payload.get("tlyric") or {}).get("lyric") or "")
            result["lines"] = _parse_lyric_lines(text)
            result["trans"] = _parse_lyric_lines(trans_text)
    except Exception as error:
        print("封面/歌词失败", str(error)[:100], flush=True)
    return result


def _art_and_lyrics_by_id(song_id: str) -> dict:
    """按网易云 song id 取封面和歌词；网络抖动时先用缓存，不让整条结果报废。"""
    import time
    import urllib.request as req

    result = {"cover": "", "lines": [], "trans": []}
    sid = str(song_id or "").strip()
    if not sid:
        return result
    cache = os.path.join(HERE, "data", "covers")
    os.makedirs(cache, exist_ok=True)
    path = os.path.join(cache, f"{sid}.png")
    if os.path.isfile(path):
        result["cover"] = path

    if not result["cover"]:
        for _ in range(3):
            try:
                with req.urlopen(f"http://127.0.0.1:3003/song/detail?ids={sid}", timeout=5) as resp:
                    detail = json.loads(resp.read().decode("utf-8", "ignore"))
                items = detail.get("songs") or []
                cover_url = ((items[0].get("al") or {}).get("picUrl") or "") if items else ""
                if cover_url:
                    with req.urlopen(cover_url, timeout=10) as resp:
                        raw = resp.read()
                    tmp = path + ".jpg"
                    with open(tmp, "wb") as fh:
                        fh.write(raw)
                    _save_center_square(tmp, path, 600)
                    os.remove(tmp)
                    result["cover"] = path
                    break
            except Exception:
                time.sleep(0.3)

    for _ in range(3):
        try:
            with req.urlopen(f"http://127.0.0.1:3003/lyric?id={sid}", timeout=5) as resp:
                payload = json.loads(resp.read().decode("utf-8", "ignore"))
            text = ((payload.get("lrc") or {}).get("lyric") or "")
            result["lines"] = _parse_lyric_lines(text)
            result["trans"] = _parse_lyric_lines(((payload.get("tlyric") or {}).get("lyric") or ""))
            break
        except Exception:
            time.sleep(0.3)
    return result





def _art_from_plugin(song: str, artist: str = "", platform: str = "", media_id: str = "") -> dict:
    """跨平台音源的封面和歌词：数据全由翻唱插件提供，这里只落盘、解析成中台格式。"""
    import hashlib

    import song_bridge

    result = {"cover": "", "lines": [], "trans": [], "via": "plugin"}
    data = song_bridge.fetch_media(song, artist, platform, media_id)
    if not data.get("ok"):
        return result

    raw_cover = data.get("cover") or b""
    if raw_cover:
        cache = os.path.join(HERE, "data", "covers")
        os.makedirs(cache, exist_ok=True)
        identity = f"{platform}:{media_id}" if media_id else f"{song}|{artist}|{platform}"
        tag = hashlib.md5(identity.encode("utf-8")).hexdigest()[:12]
        path = os.path.join(cache, f"plugin_{tag}.png")
        if not os.path.isfile(path):
            try:
                tmp = path + ".jpg"
                with open(tmp, "wb") as handle:
                    handle.write(raw_cover)
                _save_center_square(tmp, path, 600)
                os.remove(tmp)
            except Exception:
                path = ""
        if path and os.path.isfile(path):
            result["cover"] = path

    lrc = data.get("lrc") or ""
    if lrc:
        result["lines"] = [line for line in _parse_lyric_lines(lrc) if line[1]]
    result["via"] = str(data.get("source") or "plugin")
    return result
