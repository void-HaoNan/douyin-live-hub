"""播放器生命周期测试：起播、停止、自然播完三种转移。

2026-11-08 的问题：谁起进程、谁负责收、什么时候置位散在四处，
结果 /health、/state、/now 各说各话。这里用假播放器卡住三条转移。
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import time
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc


def _make_wav(path: str, seconds: float = 1.0) -> None:
    with wave.open(path, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x00" * int(8000 * seconds))


def install_fake(seconds: float) -> None:
    """装一个不发声的假播放器：seconds 秒后自己退出。"""
    def _fake(args: list):
        return subprocess.Popen([sys.executable, "-c", f"import time; time.sleep({seconds})"])

    queue_svc._spawn_player = _fake  # type: ignore[assignment]


def wait_for(predicate, timeout: float = 10.0) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return False


def main() -> int:
    failures = []
    queue_svc.probe_duration = lambda _path: 1.0  # type: ignore[assignment]
    queue_svc._ffplay_paths = list  # 不扫描、不结束用户的真实播放器
    queue_svc._pin_session_volume = lambda *_args, **_kwargs: True
    queue_svc._apply = lambda: None
    queue_svc.save_state = lambda: None

    with tempfile.TemporaryDirectory() as tmp:
        wav = os.path.join(tmp, "test.wav")
        _make_wav(wav)
        with queue_svc._lock:
            queue_svc._current = {"id": 1, "song": "测试歌", "song_id": "t1",
                                  "mode": "original", "source": "test"}

        install_fake(3.0)
        thread = threading.Thread(target=queue_svc.play, args=(wav, 1.0), daemon=True)
        thread.start()
        if not wait_for(queue_svc.player_playing, 12):
            failures.append("起播后 player_playing() 应为 True")
        item = queue_svc.player_item() or {}
        if item.get("song") != "测试歌":
            failures.append(f"起播后 player_item() 应为测试歌，实际 {item.get('song')!r}")
        if not queue_svc._play_started:
            failures.append("起播后 _play_started 不应为 0（/health 要用）")

        made = []
        actual_spawn = queue_svc._spawn_player
        def counted(args):
            proc = actual_spawn(args)
            made.append(proc)
            return proc
        queue_svc._spawn_player = counted
        duplicate = threading.Thread(target=queue_svc.play, args=(wav, 1.0), daemon=True)
        duplicate.start()
        wait_for(lambda: len(made) > 1, 1.0)
        if made:
            failures.append(f"已有播放器时又创建了 {len(made)} 个播放器")
        queue_svc.stop_playback()
        duplicate.join(timeout=3)
        for proc in made:
            if proc.poll() is None:
                proc.kill()
        thread.join(timeout=5)
        if queue_svc.player_playing() or queue_svc.player_item() is not None:
            failures.append("停止后仍残留播放器状态")

        install_fake(0.8)
        with queue_svc._lock:
            queue_svc._current = {"id": 2, "song": "播完的歌", "song_id": "t2",
                                  "mode": "original", "source": "test"}
        thread2 = threading.Thread(target=queue_svc.play, args=(wav, 1.0), daemon=True)
        thread2.start()
        if not wait_for(queue_svc.player_playing, 12):
            failures.append("第二次起播后应显示在播")
        thread2.join(timeout=8)
        if queue_svc.player_playing() or queue_svc._play_started or queue_svc.player_item() is not None:
            failures.append("自然播完后没有清理播放状态")

        def broken(_args):
            raise OSError("模拟播放器创建失败")
        queue_svc._spawn_player = broken
        with queue_svc._lock:
            queue_svc._current = {"id": 3, "song": "启动失败", "song_id": "t3", "mode": "original"}
        try:
            result = queue_svc.play(wav, 1.0)
            if result is not False:
                failures.append("播放器创建失败没有返回失败")
        except OSError:
            failures.append("播放器创建失败导致播放函数抛错")
        if queue_svc.player_playing() or queue_svc.player_item() is not None:
            failures.append("创建失败后残留了假播放项")

        import asyncio
        import json

        import hub_handlers_media

        queue_svc._restore_pending = {"song": "待恢复", "path": wav, "duration": 10, "elapsed": 2}
        queue_svc._paused = False
        with queue_svc._lock:
            queue_svc._current = None
        response = asyncio.run(hub_handlers_media.handle_snapshot(None))
        snapshot = json.loads(response.text)
        if not snapshot["state"]["paused"] or snapshot["player"]["playing"]:
            failures.append("待恢复歌曲被接口标成正在播放")
        response = asyncio.run(hub_handlers_media.handle_now(None))
        now = json.loads(response.text)
        if not now.get("paused") or now.get("playing"):
            failures.append("待恢复歌曲在 now 接口里状态错误")
        queue_svc._restore_pending = None
        with queue_svc._lock:
            queue_svc._current = None

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"播放器生命周期：{len(failures)} 项失败")
        return 1
    print("播放器生命周期：起停 / 去重 / 创建失败 / 待恢复暂停，全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
