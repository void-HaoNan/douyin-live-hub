"""把游戏解说念出来：拉中台 /tts/stream 的 PCM，本地直接播放。

插件那套播放是给平台回复用的（还带气泡同步）；解说走这条独立轻量通路，
不经过 AstrBot。用线程边收边播，同一时间只念一条，避免叠音。

播放结果只有四种，调用方必须按真实结果记账：
    completed —— 至少收到首块音频，播放器正常退出
    failed —— 合成失败、播放器起不来、管道断开、非零退出或没有音频
    preempted —— 拿到播放权后被 mic / viewer 抢占，或主动取消
    unavailable —— 没有文本、正在播另一条，或当前仲裁不允许开口
气泡和音乐压音只在首块音频之后做；没有真正开始播就不留痕迹。
"""
from __future__ import annotations

import json
import threading
import urllib.request

import bubble
import speech_arbiter

HUB = "http://127.0.0.1:8897"
_LOCK = threading.Lock()
_BUSY = {"on": False}
SAMPLE_RATE = 32000

COMPLETED = "completed"
FAILED = "failed"
PREEMPTED = "preempted"
UNAVAILABLE = "unavailable"
RESULTS = frozenset({COMPLETED, FAILED, PREEMPTED, UNAVAILABLE})


def _slider() -> float:
    """语音音量滑块（data/voice_volume.json），回复链路用它当 ffplay -volume。"""
    try:
        import hub_state
        return max(0.0, min(2.0, float(hub_state._voice_volume())))
    except Exception:  # noqa: BLE001 - 读不到按 1.0
        return 1.0


def _gain() -> float:
    """和回复链路同一个音量系数：目标响度增益 × 滑块；拿不到就按 0.86 兜底。"""
    try:
        import queue_svc
        base = float(queue_svc.voice_gain())
    except Exception:  # noqa: BLE001 - 读不到就用兜底值
        base = 2.8
    return max(0.0, min(8.0, base * _slider()))


def scale_pcm(chunk: bytes, gain: float) -> bytes:
    """把 16 位单声道 PCM 乘一个增益（解说这条链路没有系统音量可调）。"""
    if abs(float(gain) - 1.0) < 1e-3 or not chunk:
        return chunk
    try:
        import numpy as np
        samples = np.frombuffer(chunk, dtype=np.int16).astype(np.float32) * float(gain)
        return samples.clip(-32768, 32767).astype(np.int16).tobytes()
    except Exception:  # noqa: BLE001 - 没 numpy 就不缩放，宁可不齐也别炸
        return chunk


def _show_bubble(text: str, kind: str, printer) -> None:
    """首块音频到了才写气泡；写不出来不影响念。"""
    try:
        bubble.show(text, prio=bubble.policy.BUBBLE_COMMENTARY,
                    ttl=bubble.speech_ttl(text), source=kind)
    except Exception as error:  # noqa: BLE001 - 气泡写不了不影响念
        printer(f"[解说语音] 气泡没出来：{str(error)[:60]}")


def _play_pcm(text: str, printer, kind: str = "commentary") -> str:
    """用 ffplay 播放 PCM —— 和插件回复同一条播放器链路，出到同一个设备。"""
    text = str(text or "").strip()
    if not text:
        return UNAVAILABLE
    kind = speech_arbiter.canonical(kind)
    ok, _preempted = speech_arbiter.claim(kind)
    if not ok:
        printer("[解说语音] 语音回复正在说，这句先跳过")
        return UNAVAILABLE

    response = None
    proc = None
    duck = None
    result = FAILED
    first_audio = False
    try:
        import subprocess

        body = json.dumps({"text": text[:200]}).encode()
        request = urllib.request.Request(
            HUB + "/tts/stream", data=body,
            headers={"Content-Type": "application/json"}, method="POST")
        response = urllib.request.urlopen(request, timeout=30)
        status = int(getattr(response, "status", 200) or 0)
        if status != 200:
            printer(f"[解说语音] 合成失败 {status}")
            return FAILED
        if speech_arbiter.preempted(kind):
            printer("[解说语音] 被语音回复抢占，先停")
            return PREEMPTED
        try:
            from lib import voice_player

            player = voice_player.voice_ffplay()
        except Exception:  # noqa: BLE001 - 拿不到就用 ffplay，行为退回旧版
            player = "ffplay"
        proc = subprocess.Popen(
            [player, "-nodisp", "-autoexit", "-loglevel", "quiet",
             "-volume", "100", "-f", "s16le", "-ar", str(SAMPLE_RATE),
             "-ch_layout", "mono", "-i", "pipe:0"],
            stdin=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        try:
            import queue_svc as _q
            _q.register_voice_pid(proc.pid, True)   # 钉住会话音量，别继承音乐那档
        except Exception:  # noqa: BLE001 - 登记失败最多声音偏小
            pass

        chunk = response.read(4096)
        if not chunk:
            printer("[解说语音] 合成没有音频")
            if proc.stdin is not None:
                proc.stdin.close()
            return FAILED
        if speech_arbiter.preempted(kind):
            printer("[解说语音] 被语音回复抢占，先停")
            return PREEMPTED

        # 首块音频已经到手：现在才允许气泡和压音。
        first_audio = True
        gain = _gain()
        _show_bubble(text, kind, printer)
        try:
            import queue_svc as _queue
            _queue.duck_hold("commentary")
            duck = _queue
        except Exception:  # noqa: BLE001 - 压不了音乐也要能念
            pass

        stream_ok = True
        while chunk:
            if speech_arbiter.preempted(kind):
                printer("[解说语音] 被语音回复抢占，先停")
                result = PREEMPTED
                break
            if proc.stdin is None:
                stream_ok = False
                result = FAILED
                break
            proc.stdin.write(scale_pcm(chunk, gain))
            chunk = response.read(4096)

        if result != PREEMPTED:
            if proc.stdin is not None:
                proc.stdin.close()
            code = proc.wait(timeout=120)
            if first_audio and stream_ok and code == 0:
                result = COMPLETED
            else:
                result = FAILED
                if code:
                    printer(f"[解说语音] 播放器退出码 {code}")
        else:
            if proc.stdin is not None:
                proc.stdin.close()
        return result
    except BrokenPipeError:
        printer("[解说语音] 播放进程已关闭（BrokenPipe）")
        return FAILED
    except Exception as error:  # noqa: BLE001 - 播放失败不能让线程挂住
        printer(f"[解说语音] 播放失败：{str(error)[:80]}")
        return FAILED
    finally:
        if response is not None:
            try:
                response.close()
            except Exception:  # noqa: BLE001 - 关闭失败无影响
                pass
        if proc is not None and proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        if proc is not None:
            try:
                import queue_svc as _q
                _q.register_voice_pid(proc.pid, False)
            except Exception:  # noqa: BLE001 - 注销失败无影响
                pass
        if duck is not None:
            try:
                duck.duck_release("commentary", delay=1.5)
            except Exception:  # noqa: BLE001 - 释放失败不影响下一句
                pass
        speech_arbiter.release(kind)


def speak(text: str, printer=print, kind: str = "commentary",
          on_result=None) -> str:
    """同步念一句；返回 completed / failed / preempted / unavailable。"""
    value = str(text or "").strip()
    result = UNAVAILABLE
    acquired = False
    if value:
        with _LOCK:
            if not _BUSY["on"]:
                _BUSY["on"] = True
                acquired = True
        if acquired:
            try:
                result = _play_pcm(value, printer, kind)
            except Exception as error:  # noqa: BLE001 - 最后一道兜底
                printer(f"[解说语音] 播放失败：{str(error)[:80]}")
                result = FAILED
            finally:
                with _LOCK:
                    _BUSY["on"] = False
    if result not in RESULTS:
        result = FAILED
    if on_result is not None:
        try:
            on_result(result)
        except Exception as error:  # noqa: BLE001 - 回调坏了不能影响播放
            printer(f"[解说语音] 结果回调失败：{str(error)[:60]}")
    return result


def speak_async(text: str, printer=print, kind: str = "commentary",
                on_result=None) -> None:
    """后台念一句，on_result 收到真实播放结果；进程和租约都在 speak 内清干净。"""
    value = str(text or "").strip()
    if not value:
        if on_result is not None:
            try:
                on_result(UNAVAILABLE)
            except Exception as error:  # noqa: BLE001 - 回调坏了不能抛出
                printer(f"[解说语音] 结果回调失败：{str(error)[:60]}")
        return

    def run() -> None:
        speak(value, printer, kind, on_result=on_result)

    try:
        threading.Thread(target=run, daemon=True).start()
    except Exception as error:  # noqa: BLE001 - 起不了线程也要把结果告诉调用方
        printer(f"[解说语音] 启动播放线程失败：{str(error)[:60]}")
        if on_result is not None:
            try:
                on_result(FAILED)
            except Exception as callback_error:  # noqa: BLE001 - 回调坏了不能抛出
                printer(f"[解说语音] 结果回调失败：{str(callback_error)[:60]}")
