"""取歌助手：由 AstrBot 的解释器执行，直接调翻唱插件的音源路由。

为什么要单独一个文件 + 另一个解释器：
- 插件的 `source_router` / `netease_fetch` / 平台源要 `astrbot.core`，
  中台自己的 `runtime\\python.exe` 里没有这个包（实测 `No module named 'astrbot.core'`）；
- 所以中台不重写取歌逻辑，起一个子进程用 AstrBot 的 venv 跑这个文件，
  插件想怎么取就怎么取，中台只收最后那行 JSON。

输出约定：stdout 最后一行是 JSON `{"ok":bool,"path":str,"platform":str,"error":str}`，
其余日志照常打到 stderr/stdout，由调用方只解析最后一行。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys

PLUGINS = os.environ.get("CHORUS_PLUGINS_DIR") or os.path.join(
    os.path.expanduser("~"), "data", "plugins")
DEFAULT_OUT = ""   # 由中台通过 argv[2] 传进来；不写死本机路径
SOURCE_ORDER = ["netease", "qqmusic", "kugou", "kuwo"]


async def fetch(song: str, out_dir: str, song_id: str = "", artist: str = "") -> dict:
    if PLUGINS and PLUGINS not in sys.path:
        sys.path.insert(0, PLUGINS)
    from astrbot_plugin_chorus_cover import netease_fetch
    from astrbot_plugin_chorus_cover.source_router import SourceRouter

    os.makedirs(out_dir, exist_ok=True)
    fetcher = netease_fetch.NeteaseFetcher(api_base="http://127.0.0.1:3003")
    router = None
    try:
        if song_id:
            path, reason, _trial = await fetcher.fetch_song(song_id, out_dir)
            return {"ok": bool(path), "path": path or "", "platform": "netease",
                    "title": song, "artists": artist, "error": "" if path else str(reason or "指定歌曲 ID 下载失败")}
        router = SourceRouter(netease_fetcher=fetcher, dest_dir=out_dir,
                              source_order=list(SOURCE_ORDER))
        found, reason, _attempts = await router.find_song(song, "")
        if not found:
            return {"ok": False, "path": "", "platform": "",
                    "error": f"插件没找到：{str(reason)[:160]}"}
        picked = await router.fetch_audio(found)
        path = str(getattr(picked, "path", "") or "")
        candidate = getattr(picked, "candidate", None)
        return {"ok": bool(path), "path": path,
                "platform": str(getattr(picked, "source", "") or ""),
                "title": str(getattr(candidate, "title", "") or ""),
                "artists": str(getattr(candidate, "artists", "") or ""),
                "error": "" if path else str(getattr(picked, "reason", "") or "没拿到文件")}
    finally:
        # 关连接失败不影响取歌结果；用 suppress 而不是 pass（ruff S110）
        import contextlib

        if router is not None:
            with contextlib.suppress(Exception):
                await router.close()
        with contextlib.suppress(Exception):
            await fetcher.close()


def main() -> int:
    song = sys.argv[1] if len(sys.argv) > 1 else ""
    out_dir = (sys.argv[2] if len(sys.argv) > 2 else "") or DEFAULT_OUT or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data", "songs_chorus")
    song_id = sys.argv[3] if len(sys.argv) > 3 else ""
    artist = sys.argv[4] if len(sys.argv) > 4 else ""
    try:
        result = asyncio.run(fetch(song, out_dir, song_id=song_id, artist=artist))
    except Exception as error:  # noqa: BLE001 - 失败也要给调用方一行 JSON
        result = {"ok": False, "path": "", "platform": "",
                  "error": f"{type(error).__name__}: {str(error)[:160]}"}
    print(json.dumps(result, ensure_ascii=False), flush=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
