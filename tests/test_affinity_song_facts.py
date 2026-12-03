from __future__ import annotations

import hashlib
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc
from lib.song_ledger import SongLedger

SOURCE_NOTICES = os.path.join(ROOT, "data", "notices.jsonl")
_SOURCE_NOTICES_BEFORE = None
_NOTICE_TMP = None
_OLD_DATA_ENV = None


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def setUpModule():
    global _SOURCE_NOTICES_BEFORE, _NOTICE_TMP, _OLD_DATA_ENV
    _SOURCE_NOTICES_BEFORE = _sha(SOURCE_NOTICES)
    _NOTICE_TMP = tempfile.mkdtemp(prefix="affinity_song_notice_")
    _OLD_DATA_ENV = os.environ.get("PYMSS_DATA_DIR")
    os.environ["PYMSS_DATA_DIR"] = _NOTICE_TMP


def tearDownModule():
    if _OLD_DATA_ENV is None:
        os.environ.pop("PYMSS_DATA_DIR", None)
    else:
        os.environ["PYMSS_DATA_DIR"] = _OLD_DATA_ENV
    if _NOTICE_TMP:
        shutil.rmtree(_NOTICE_TMP, ignore_errors=True)
    if _sha(SOURCE_NOTICES) != _SOURCE_NOTICES_BEFORE:
        raise AssertionError(f"测试写到源码 data/notices.jsonl：{SOURCE_NOTICES}")


class SongFactTests(unittest.TestCase):
    def setUp(self):
        self.old_queue = queue_svc._queue
        self.old_current = queue_svc._current
        self.old_seq = queue_svc._seq
        self.old_admissions = dict(queue_svc._ADMISSION_RESULTS)
        self.old_requests = list(queue_svc._REQUEST_TIMES)
        queue_svc._queue = []
        queue_svc._current = None
        queue_svc._seq = 0
        queue_svc._ADMISSION_RESULTS.clear()
        queue_svc._REQUEST_TIMES.clear()
        self.patches = [
            mock.patch.object(queue_svc, "save_state", lambda: None),
            mock.patch.object(queue_svc, "_kick_prepare", lambda: None),
            mock.patch.object(queue_svc, "cover_retry_allowed", lambda _song: True),
            mock.patch.object(queue_svc.game_mode, "cover_allowed", lambda: True),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        queue_svc._queue = self.old_queue
        queue_svc._current = self.old_current
        queue_svc._seq = self.old_seq
        queue_svc._ADMISSION_RESULTS.clear()
        queue_svc._ADMISSION_RESULTS.update(self.old_admissions)
        queue_svc._REQUEST_TIMES[:] = self.old_requests

    def test_accepted_original_and_cover_record_song_once(self):
        with mock.patch("affinity.record", return_value={}) as record:
            original = queue_svc.submit(
                "虚构原曲", "虚构观众", "douyin", 0, "original",
                command_id="cmd-original-fact", queue_item_id="queue-original-fact",
                viewer_key="douyin:fake-user", event_id="event-original-fact",
            )
            cover = queue_svc.submit(
                "虚构翻唱", "虚构观众", "douyin", 0, "cover",
                command_id="cmd-cover-fact", queue_item_id="queue-cover-fact",
                viewer_key="douyin:fake-user", event_id="event-cover-fact",
            )
            repeated = queue_svc.submit(
                "虚构翻唱", "虚构观众", "douyin", 0, "cover",
                command_id="cmd-cover-fact", queue_item_id="queue-cover-fact",
                viewer_key="douyin:fake-user", event_id="event-cover-fact",
            )

        self.assertTrue(original["ok"])
        self.assertTrue(cover["ok"])
        self.assertTrue(repeated["duplicate"])
        self.assertEqual(record.call_count, 2)
        for call, kind, item_id in zip(
            record.call_args_list,
            ("song", "song"),
            ("queue-original-fact", "queue-cover-fact"),
        ):
            args, kwargs = call
            self.assertEqual(args, ("虚构观众", kind))
            self.assertEqual(kwargs["source"], "douyin")
            self.assertEqual(kwargs["viewer_key"], "douyin:fake-user")
            self.assertEqual(kwargs["event_id"], f"song:{item_id}")
            self.assertIsInstance(kwargs["ts"], float)

    def test_rejected_and_missing_viewer_do_not_record_song(self):
        with mock.patch("affinity.record", return_value={}) as record, \
                mock.patch.object(queue_svc.song_limits, "evaluate", return_value={"ok": False}):
            rejected = queue_svc.submit(
                "虚构拒歌", "虚构观众", "douyin", 0, "cover",
                command_id="cmd-rejected-fact", queue_item_id="queue-rejected-fact",
                viewer_key="douyin:fake-user",
            )
        self.assertFalse(rejected["ok"])
        record.assert_not_called()

        with mock.patch("affinity.record", return_value={}) as record:
            accepted = queue_svc.submit(
                "虚构匿名歌", "虚构观众", "douyin", 0, "original",
                command_id="cmd-anonymous-fact", queue_item_id="queue-anonymous-fact",
            )
        self.assertTrue(accepted["ok"])
        record.assert_not_called()

    def test_song_write_failure_does_not_break_admission(self):
        with mock.patch("affinity.record", side_effect=OSError("fake disk failure")), \
                mock.patch.object(queue_svc.log, "warning") as warning:
            result = queue_svc.submit(
                "虚构容错歌", "虚构观众", "douyin", 0, "original",
                command_id="cmd-write-fail", queue_item_id="queue-write-fail",
                viewer_key="douyin:fake-user",
            )
        self.assertTrue(result["ok"])
        self.assertEqual(len(queue_svc._queue), 1)
        warning.assert_called()


class SingFactTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = SongLedger(Path(self.tmp.name) / "facts.db")
        self.db.credit_gift({
            "event_id": "gift-fake-fact", "viewer_key": "douyin:fake-user",
            "unit_value": 10, "quantity": 1,
        }, 10)
        self.item = {
            "queue_item_id": "queue-sing-fact", "command_id": "cmd-sing-fact",
            "viewer_key": "douyin:fake-user", "mode": "cover", "song": "虚构翻唱",
            "user": "虚构观众", "source": "douyin", "at": 123.0,
        }
        self.db.freeze(self.item, 10)

    def tearDown(self):
        self.tmp.cleanup()

    def test_only_natural_cover_completion_records_sing_once(self):
        with mock.patch("affinity.record", return_value={}) as record:
            queue_svc.finish_business_item(self.item, "completed", "cover", "", self.db)
            queue_svc.finish_business_item(self.item, "completed", "cover", "", self.db)

        record.assert_called_once()
        args, kwargs = record.call_args
        self.assertEqual(args, ("虚构观众", "sing"))
        self.assertEqual(kwargs["source"], "douyin")
        self.assertEqual(kwargs["viewer_key"], "douyin:fake-user")
        self.assertEqual(kwargs["event_id"], "sing:queue-sing-fact")
        self.assertIsInstance(kwargs["ts"], float)
        self.assertEqual(self.db.balance("douyin:fake-user")["reserved"], 0)

    def test_other_outcomes_and_missing_viewer_do_not_record_sing(self):
        outcomes = ("failed", "skipped", "cancelled", "degraded", "duplicate")
        for index, outcome in enumerate(outcomes):
            item = dict(self.item, queue_item_id=f"queue-no-sing-{index}",
                        command_id=f"cmd-no-sing-{index}")
            if outcome != "duplicate":
                self.db.freeze(item, 10)
            with mock.patch("affinity.record", return_value={}) as record:
                queue_svc.finish_business_item(item, outcome, "cover", "fake", self.db)
            record.assert_not_called()

        anonymous = dict(self.item, queue_item_id="queue-anonymous-sing",
                         command_id="cmd-anonymous-sing", viewer_key="")
        self.db.freeze(anonymous, 10)
        with mock.patch("affinity.record", return_value={}) as record:
            queue_svc.finish_business_item(anonymous, "completed", "original", "", self.db)
            queue_svc.finish_business_item(anonymous, "completed", "cover", "", self.db)
        record.assert_not_called()

    def test_sing_write_failure_does_not_break_settlement(self):
        with mock.patch("affinity.record", side_effect=OSError("fake disk failure")), \
                mock.patch.object(queue_svc.log, "warning") as warning:
            balance = queue_svc.finish_business_item(self.item, "completed", "cover", "", self.db)
        self.assertEqual(balance["reserved"], 0)
        self.assertEqual(balance["available"], 0)
        warning.assert_called()


if __name__ == "__main__":
    unittest.main()
