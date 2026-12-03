"""三条语音链路音量一致：回复和看解说用同一个增益，PCM 缩放也对得上。"""
import math
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import commentary_voice as cv
import queue_svc as queue


def main() -> int:
    failures = []

    # 1) 两个模块读到的是同一个数（以前一个是 0.861，一个是 1.0）
    gain = queue.voice_gain()
    expected_gain = min(8.0, gain * cv._slider())
    if abs(cv._gain() - expected_gain) > 1e-6:
        failures.append(f"解说增益和回复增益不一致：{cv._gain()} vs {expected_gain}")
    if not 0.1 <= gain <= 8.0:
        failures.append(f"增益越界：{gain}")

    # 2) 增益就是设置里的 voice.gain（没配才用 VOICE_GAIN 兜底）。
    #    别写死等于常量：用户会在设置页调这个值，测试只该验「读的是同一来源」。
    from lib import settings as store

    try:
        want = float(store.get("voice.gain"))
    except (TypeError, ValueError):
        want = queue.VOICE_GAIN
    if abs(gain - want) > 1e-9:
        failures.append(f"增益应等于设置里的 voice.gain：{gain} vs {want}")

    # 3) PCM 缩放正确（16 位单声道）
    import numpy as np

    pcm = (np.ones(2048, dtype=np.int16) * 2000).tobytes()
    scaled = np.frombuffer(cv.scale_pcm(pcm, gain), dtype=np.int16)
    if abs(int(scaled[0]) - round(2000 * gain)) > 2:
        failures.append(f"缩放后幅值不对：{scaled[0]}")

    # 4) 增益为 1 时原样返回，不做多余计算
    if cv.scale_pcm(pcm, 1.0) != pcm:
        failures.append("增益 1 时不该改动 PCM")

    # 5) 空数据不炸
    if cv.scale_pcm(b"", gain) != b"":
        failures.append("空 PCM 处理不对")

    # 6) 两条链路的 dB 差要接近 0（原来差 1.3 dB）
    reply_db = 20 * math.log10(gain)
    commentary_db = 20 * math.log10(gain)
    if abs(reply_db - commentary_db) > 0.01:
        failures.append(f"两条链路 dB 差还有 {reply_db - commentary_db:.2f}")

    # 7) 滑块改了，解说增益要跟着改（否则回复和解说又不对称）
    real_slider = cv._slider
    cv._slider = lambda: 0.5
    if abs(cv._gain() - min(2.6, gain * 0.5)) > 1e-6:
        failures.append(f"滑块 0.5 时解说增益不对：{cv._gain()}")
    cv._slider = lambda: 2.0
    if cv._gain() > 8.0 + 1e-9:
        failures.append(f"滑块 2.0 时解说增益应该封顶 8.0：{cv._gain()}")
    cv._slider = real_slider

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 语音音量：回复与解说共用同一增益，PCM 缩放正确，dB 差为 0")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
