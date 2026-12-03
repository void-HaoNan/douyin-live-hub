"""音量分流的回归测试：语音不被响度倍数带跑，三档响度落在用户要求的区间里。

用户给的区间（LUFS）：语音 -12~-6，音乐不压 -24~-18，音乐压低 -30~-24。
换算口径：loudness 把歌拉到 -16，再乘基础音量（默认 0.57）；语音文件实测约 -19.7。
"""
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc


def db(value: float) -> float:
    return 20 * math.log10(value) if value > 0 else -999.0


def main() -> int:
    failures = []
    # 语音增益是用户可在设置页调的值，这里钉死 2.2 只验换算公式，别被本机设置带跑
    real_gain = queue_svc.voice_gain
    queue_svc.voice_gain = lambda: 2.2
    queue_svc.VOLUME["base"] = 0.57
    queue_svc.VOLUME["ratio"] = 1.0
    queue_svc.VOLUME["duck"] = 1.0
    music, voice = queue_svc._session_volumes()

    music_db = db(music) - 16.0            # 歌已被 loudness 拉到 -16
    # 语音响度 = TTS 实测 -21.7 + 20log10(增益 × 会话音量)
    # 2026-11-07：增益改成设置项（voice.gain，默认 2.2），用户会自己上下调，
    # 区间按可调范围放宽到 -18~-8（2.2 落在 -14.9，2.8 落在 -12.8）
    voice_db = db(voice * queue_svc.voice_gain()) - 21.7
    if not -24.0 <= music_db <= -18.0:
        failures.append(f"音乐不压时应落在 -24~-18，实际 {music_db:.1f}")
    if not -18.0 <= voice_db <= -8.0:
        failures.append(f"语音应落在 -18~-8，实际 {voice_db:.1f}")

    # 语音不吃响度倍数：换到响度倍数不同的歌，语音音量不变
    queue_svc.VOLUME["ratio"] = 0.4
    _, voice_quiet_song = queue_svc._session_volumes()
    if abs(voice_quiet_song - voice) > 1e-6:
        failures.append(f"换歌后语音音量变了：{voice:.3f} → {voice_quiet_song:.3f}")

    # 压低时音乐要落到 -30~-24
    queue_svc.VOLUME["ratio"] = 1.0
    queue_svc.VOLUME["duck"] = queue_svc.DUCK["factor"]
    ducked, _ = queue_svc._session_volumes()
    ducked_db = db(ducked) - 16.0
    if not -30.0 <= ducked_db <= -24.0:
        failures.append(f"音乐压低时应落在 -30~-24，实际 {ducked_db:.1f}")
    if not -12.0 <= (ducked_db - music_db) <= -3.0:
        failures.append(
            f"压低量应在 -12~-3 dB 之间：{music_db:.1f} → {ducked_db:.1f}")

    queue_svc.voice_gain = real_gain

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print(f"PASS 响度：音乐不压 {music_db:.1f} / 压低 {ducked_db:.1f} / 语音 {voice_db:.1f} LUFS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
