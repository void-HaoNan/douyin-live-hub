"""语音专用播放器：把 ffplay 复制成 ffplay_voice.exe，让 Windows 把它当成另一个程序。

背景（2026-11-10）：Windows 按 exe 记忆「每应用音量」，音乐和语音都用 ffplay.exe 时，
新起的语音会继承音乐当前的音量（切歌时尤其明显，语音跟着歌曲忽大忽小）。按进程会话
去钉音量只能事后补救；复制一份 exe 是根上分开：音乐的 ffplay.exe 和语音的
ffplay_voice.exe 各记各的音量，互不继承、互不影响。
"""

from __future__ import annotations

import os
import shutil

_CACHE = {"path": ""}


def voice_ffplay() -> str:
    """语音播放器路径：优先 ffplay_voice.exe（同目录自动复制），拿不到退回 ffplay。"""
    if _CACHE["path"]:
        return _CACHE["path"]
    ffplay = shutil.which("ffplay") or "ffplay"
    if not os.path.isabs(ffplay) or not os.path.isfile(ffplay):
        return ffplay
    target = os.path.join(os.path.dirname(ffplay), "ffplay_voice.exe")
    if not os.path.isfile(target):
        try:
            shutil.copy2(ffplay, target)
        except OSError:
            return ffplay
    _CACHE["path"] = target
    return target
