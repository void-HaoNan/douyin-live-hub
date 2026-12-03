from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import tempfile
import time
import wave
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc
from lib.song_ledger import SongLedger

SOURCE_NOTICES = os.path.join(ROOT, "data", "notices.jsonl")
_NOTICE_TMP = tempfile.mkdtemp(prefix="settlement_notice_")
_OLD_DATA_ENV = os.environ.get("PYMSS_DATA_DIR")
os.environ["PYMSS_DATA_DIR"] = _NOTICE_TMP


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def paid_item(ledger, item_id="queue-1", command_id="cmd-1"):
    ledger.credit_gift({"event_id": f"gift-{command_id}", "viewer_key": "douyin:u1",
                        "unit_value": 10, "quantity": 1}, 10)
    item = {"queue_item_id": item_id, "command_id": command_id,
            "viewer_key": "douyin:u1", "mode": "cover", "song": "测试歌",
            "user": "测试观众", "source": "douyin", "at": time.time()}
    ledger.freeze(item, 10)
    return item


def make_wav(path):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(8000)
        handle.writeframes(b"\x00\x00" * 800)


def main() -> int:
    failures = []
    source_notices_before = _sha(SOURCE_NOTICES)
    record_patch = mock.patch("affinity.record", return_value={})
    record_patch.start()
    with tempfile.TemporaryDirectory() as tmp:
        for outcome in ("failed", "skipped", "cancelled", "degraded"):
            case_db = SongLedger(Path(tmp) / f"{outcome}.db")
            item = paid_item(case_db, f"queue-{outcome}", f"cmd-{outcome}")
            queue_svc.finish_business_item(item, outcome, "cover", "test", case_db)
            balance = case_db.balance("douyin:u1")
            if balance["available"] != 1 or balance["reserved"] != 0:
                failures.append(f"{outcome} 应解除冻结：{balance}")
        complete_db = SongLedger(Path(tmp) / "complete.db")
        item = paid_item(complete_db, "queue-complete", "cmd-complete")
        queue_svc.finish_business_item(item, "completed", "cover", "", complete_db)
        if complete_db.balance("douyin:u1")["available"] != 0:
            failures.append("自然完成翻唱应消耗一次")
        original_db = SongLedger(Path(tmp) / "original.db")
        item = paid_item(original_db, "queue-original", "cmd-original")
        queue_svc.finish_business_item(item, "completed", "original", "降级", original_db)
        if original_db.balance("douyin:u1")["available"] != 1:
            failures.append("降级原曲不得消耗次数")

        free_db = SongLedger(Path(tmp) / "free-finish.db")
        free_db.credit_gift({"event_id": "gift-free-finish", "viewer_key": "douyin:u1",
                             "unit_value": 10, "quantity": 1}, 10)
        free_item = {"queue_item_id": "queue-free-finish", "command_id": "cmd-free-finish",
                     "viewer_key": "douyin:u1", "mode": "cover", "song": "免费完成",
                     "user": "测试观众", "source": "douyin", "at": time.time()}
        free_db.register(free_item)
        free_db.mark_queued("queue-free-finish")
        with mock.patch.object(queue_svc.notice_bus, "publish"):
            free_balance = queue_svc.finish_business_item(
                free_item, "failed", "cover", "test", free_db)
        if free_balance != {"available": 1, "reserved": 0, "remainder": 0}:
            failures.append(f"免费指令非结算收尾不得返回假余额：{free_balance}")
        if free_db.balance("douyin:u1") != {"available": 1, "reserved": 0, "remainder": 0}:
            failures.append("免费指令非结算收尾不得改变余额")
        with free_db._connect() as conn:
            status = conn.execute(
                "SELECT status FROM commands WHERE command_id='cmd-free-finish'").fetchone()[0]
            release_rows = conn.execute(
                "SELECT COUNT(*) FROM ledger_entries WHERE kind='release'").fetchone()[0]
        if status != "released":
            failures.append(f"免费指令非结算收尾后状态应为 released，实际 {status}")
        if release_rows != 0:
            failures.append("免费指令非结算收尾不得写返还流水")

        ledger = SongLedger(Path(tmp) / "settlement.db")

        with tempfile.TemporaryDirectory() as state_tmp:
            old_queue, old_current, old_seq = queue_svc._queue, queue_svc._current, queue_svc._seq
            old_save, old_kick = queue_svc.save_state, queue_svc._kick_prepare
            old_retry = queue_svc.cover_retry_allowed
            queue_svc._queue, queue_svc._current, queue_svc._seq = [], None, 0
            queue_svc.save_state = lambda: None
            queue_svc._kick_prepare = lambda: None
            queue_svc.cover_retry_allowed = lambda _song: True
            try:
                result = queue_svc.submit("测试歌", "测试观众", "douyin", 0, "cover",
                                          command_id="cmd-submit", queue_item_id="queue-submit",
                                          viewer_key="douyin:u1")
                item = queue_svc._queue[0]
                for key, expected in (("command_id", "cmd-submit"), ("queue_item_id", "queue-submit"),
                                      ("viewer_key", "douyin:u1")):
                    if item.get(key) != expected:
                        failures.append(f"队列项缺少 {key}：{item}")
                if result.get("queue_item_id") != "queue-submit":
                    failures.append(f"提交结果缺少任务 ID：{result}")
            finally:
                queue_svc._queue, queue_svc._current, queue_svc._seq = old_queue, old_current, old_seq
                queue_svc.save_state, queue_svc._kick_prepare = old_save, old_kick
                queue_svc.cover_retry_allowed = old_retry

        item = paid_item(ledger, "queue-skip", "cmd-skip")
        with mock.patch.object(queue_svc, "_LEDGER", ledger), \
                mock.patch.object(queue_svc, "_player_process", return_value=None), \
                mock.patch.object(queue_svc, "_ffplay_paths", return_value=[]), \
                mock.patch.object(queue_svc, "stop_playback", lambda: None), \
                mock.patch.object(queue_svc, "save_state", lambda: None), \
                mock.patch("ambient.skip_current", lambda: None):
            queue_svc._current = item
            queue_svc.skip_current()
            if ledger.balance("douyin:u1")["reserved"] != 0:
                failures.append("跳过当前翻唱应解除冻结")

        play_now_db = SongLedger(Path(tmp) / "play-now.db")
        item = paid_item(play_now_db, "queue-play-now", "cmd-play-now")
        play_now_db.mark_queued("queue-play-now")
        old_current = queue_svc._current
        old_queue = list(queue_svc._queue)
        old_skipped = queue_svc._SKIPPED["on"]
        try:
            queue_svc._current = item
            queue_svc._queue = []
            with mock.patch.object(queue_svc, "_LEDGER", play_now_db), \
                    mock.patch.object(queue_svc, "stop_playback", lambda: None), \
                    mock.patch.object(queue_svc, "save_state", lambda: None), \
                    mock.patch.object(queue_svc, "submit", return_value={"ok": True}):
                queue_svc.play_now("背景下一首", "ambient-id")
            balance = play_now_db.balance("douyin:u1")
            if balance != {"available": 1, "reserved": 0, "remainder": 0}:
                failures.append(f"歌单选中即播应返还当前翻唱次数：{balance}")
            with play_now_db._connect() as conn:
                status = conn.execute("SELECT status FROM commands WHERE command_id='cmd-play-now'").fetchone()[0]
            if status != "released":
                failures.append(f"歌单选中即播后指令状态应为 released，实际 {status}")
        finally:
            queue_svc._current = old_current
            queue_svc._queue = old_queue
            queue_svc._SKIPPED["on"] = old_skipped

        with tempfile.TemporaryDirectory() as state_tmp:
            item = paid_item(ledger, "queue-expired", "cmd-expired")
            item["at"] = 0
            state = Path(state_tmp) / "queue.json"
            state.write_text(json.dumps({"queue": [item], "current": None, "resume": {}}), encoding="utf-8")
            with mock.patch.object(queue_svc, "STATE", str(state)), \
                    mock.patch.object(queue_svc, "_LEDGER", ledger):
                queue_svc.load_queue()
            if ledger.balance("douyin:u1")["reserved"] != 0:
                failures.append("过期待播应解除冻结")

        wav = Path(tmp) / "test.wav"
        make_wav(wav)
        play_db = SongLedger(Path(tmp) / "play.db")
        item = paid_item(play_db, "queue-play", "cmd-play")
        with mock.patch.object(queue_svc, "probe_duration", lambda _path: 0.1), \
                mock.patch.object(queue_svc, "_ffplay_paths", list), \
                mock.patch.object(queue_svc, "_pin_session_volume", lambda *_a, **_k: True), \
                mock.patch.object(queue_svc, "_session_volumes", lambda: (0.5, 1.0)), \
                mock.patch.object(queue_svc, "_apply", lambda *_a, **_k: None), \
                mock.patch.object(queue_svc, "_load_volume", lambda: 0.5), \
                mock.patch.object(queue_svc, "save_state", lambda: None), \
                mock.patch.object(queue_svc, "_spawn_player",
                                  lambda args: __import__("subprocess").Popen(
                                      [sys.executable, "-c", "import time;time.sleep(0.1)"])):
            queue_svc._current = item
            queue_svc.play(str(wav), 0.1)
            outcome, reason = queue_svc.play_outcome()
            if outcome != "completed":
                failures.append(f"假播放器自然结束应为 completed，实际 {outcome}/{reason}")
            queue_svc.finish_business_item(item, outcome, "cover", reason, play_db)
            if play_db.balance("douyin:u1")["available"] != 0:
                failures.append("真实播放生命周期完成后未结算")

        play_fail_db = SongLedger(Path(tmp) / "play-fail.db")
        with mock.patch.object(queue_svc, "_ffplay_paths", list), \
                mock.patch.object(queue_svc, "_spawn_player", side_effect=OSError("模拟启动失败")):
            item = paid_item(play_fail_db, "queue-play-fail", "cmd-play-fail")
            queue_svc._current = item
            queue_svc.play(str(wav), 0.1)
            outcome, _reason = queue_svc.play_outcome()
            if outcome != "failed":
                failures.append(f"播放器启动失败应为 failed，实际 {outcome}")
            queue_svc.finish_business_item(item, outcome, "cover", "start failed", play_fail_db)
            if play_fail_db.balance("douyin:u1")["available"] != 1:
                failures.append("播放器启动失败未返还")

    record_patch.stop()
    if _sha(SOURCE_NOTICES) != source_notices_before:
        failures.append(f"测试写到源码 data/notices.jsonl：{SOURCE_NOTICES}")
    if _OLD_DATA_ENV is None:
        os.environ.pop("PYMSS_DATA_DIR", None)
    else:
        os.environ["PYMSS_DATA_DIR"] = _OLD_DATA_ENV
    shutil.rmtree(_NOTICE_TMP, ignore_errors=True)
    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("队列结算测试通过：完成 / 跳过 / 失败 / 降级 / 过期 / 播放生命周期")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
