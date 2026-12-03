from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import affinity
import queue_svc
from lib import song_limits

NOW = 1_000_000.0
SOURCE_AFFINITY = os.path.join(ROOT, "data", "affinity.json")
_SOURCE_AFFINITY_BEFORE = None


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def setUpModule():
    global _SOURCE_AFFINITY_BEFORE
    _SOURCE_AFFINITY_BEFORE = _sha(SOURCE_AFFINITY)


def tearDownModule():
    if _sha(SOURCE_AFFINITY) != _SOURCE_AFFINITY_BEFORE:
        raise AssertionError(f"测试写到源码 data/affinity.json：{SOURCE_AFFINITY}")


def context(**changes):
    value = {
        "now": NOW,
        "guarded": True,
        "queue_len": 0,
        "request_rate": 0,
        "viewer_pending": 0,
        "song_key": "song-a",
        "viewer_key": "viewer-a",
        "song": "歌 A",
        "event_id": "event-a",
        "command_id": "command-a",
        "seen_event_ids": set(),
        "seen_command_ids": set(),
    }
    value.update(changes)
    return value


class AdmissionTests(unittest.TestCase):
    def setUp(self):
        song_limits.reset()

    def test_low_load_only_applies_event_and_command_idempotency(self):
        song_limits.remember("song-a", "viewer-a", NOW)
        base = context(queue_len=3, request_rate=12, viewer_pending=20)
        first = song_limits.evaluate(base)
        self.assertTrue(first["ok"], first)
        self.assertFalse(first["high_load"])

        repeated_event = context(**base) | {"seen_event_ids": {"event-a"}}
        verdict = song_limits.evaluate(repeated_event)
        self.assertTrue(verdict["duplicate"])
        self.assertEqual(verdict["reason"], "event-duplicate")
        repeated_command = context(**base) | {"seen_command_ids": {"command-a"}}
        verdict = song_limits.evaluate(repeated_command)
        self.assertTrue(verdict["duplicate"])
        self.assertEqual(verdict["reason"], "command-duplicate")

    def test_pending_four_or_rate_above_twelve_enters_high_load(self):
        by_pending = song_limits.evaluate(context(queue_len=4, request_rate=0))
        self.assertTrue(by_pending["high_load"])
        by_rate = song_limits.evaluate(context(queue_len=0, request_rate=12.1))
        self.assertTrue(by_rate["high_load"])
        at_rate_boundary = song_limits.evaluate(context(queue_len=3, request_rate=12))
        self.assertFalse(at_rate_boundary["high_load"])

    def test_high_load_global_limit_has_reason_and_retry_condition(self):
        verdict = song_limits.evaluate(context(queue_len=12, request_rate=13))
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["reason"], "queue-full")
        self.assertEqual(verdict["retry_condition"], "pending<12")
        self.assertIn("12", verdict["note"])

    def test_high_load_viewer_pending_limit(self):
        verdict = song_limits.evaluate(context(queue_len=4, viewer_pending=2))
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["reason"], "viewer-pending")
        self.assertEqual(verdict["retry_condition"], "viewer-pending<2")

    def test_high_load_viewer_command_rate_limit(self):
        for index in range(6):
            song_limits.remember(f"song-{index}", "viewer-a", NOW + index)
        verdict = song_limits.evaluate(context(queue_len=4, request_rate=13,
                                               song_key="new-song", now=NOW + 10))
        self.assertFalse(verdict["ok"])
        self.assertEqual(verdict["reason"], "viewer-rate")
        self.assertEqual(verdict["retry_condition"], "viewer-rate<6/min")
        self.assertAlmostEqual(verdict["retry_after"], 50)

    def test_exact_duplicate_only_in_high_load(self):
        song_limits.remember("song-a", "viewer-a", NOW)
        low = song_limits.evaluate(context(queue_len=3, now=NOW + 1))
        self.assertTrue(low["ok"])
        high = song_limits.evaluate(context(queue_len=4, now=NOW + 1))
        self.assertTrue(high["duplicate"])
        self.assertEqual(high["reason"], "just-requested")
        self.assertAlmostEqual(high["retry_after"], 19)
        later = song_limits.evaluate(context(queue_len=4, now=NOW + 20))
        self.assertTrue(later["ok"])

    def test_unguarded_ambient_retries_bypass_limits_but_not_idempotency(self):
        verdict = song_limits.evaluate(context(guarded=False, queue_len=50,
                                               request_rate=100, viewer_pending=50))
        self.assertTrue(verdict["ok"])
        duplicate = song_limits.evaluate(context(guarded=False,
                                                 seen_command_ids={"command-a"}))
        self.assertTrue(duplicate["duplicate"])


class OrderTests(unittest.TestCase):
    def test_manual_mode_waiting_and_stable_tiebreak(self):
        cover = {"mode": "cover", "source": "douyin", "manual": False,
                 "at": NOW, "queue_item_id": "q-cover", "priority": 999999}
        original = {"mode": "original", "source": "douyin", "manual": False,
                    "at": NOW, "queue_item_id": "q-original", "priority": 0}
        ambient = {"mode": "original", "source": "ambient", "manual": False,
                   "at": NOW, "queue_item_id": "q-ambient", "priority": 999999}
        manual = dict(ambient, source="console", manual=True, queue_item_id="q-manual")
        self.assertLess(song_limits.order_key(manual, NOW),
                        song_limits.order_key(cover, NOW))
        self.assertLess(song_limits.order_key(cover, NOW),
                        song_limits.order_key(original, NOW))
        self.assertLess(song_limits.order_key(original, NOW),
                        song_limits.order_key(ambient, NOW))
        self.assertEqual(song_limits.order_key(cover, NOW),
                         song_limits.order_key(dict(cover, priority=1), NOW))

    def test_wait_bonus_is_capped_and_ties_use_at_then_queue_item_id(self):
        young = {"mode": "original", "source": "douyin", "at": NOW,
                 "queue_item_id": "b"}
        old = dict(young, at=NOW - 300, queue_item_id="a")
        self.assertLess(song_limits.order_key(old, NOW), song_limits.order_key(young, NOW))
        capped = dict(young, at=NOW - 600)
        older = dict(young, at=NOW - 6000)
        self.assertEqual(song_limits.order_key(capped, NOW)[:2],
                         song_limits.order_key(older, NOW)[:2])
        self.assertLess(song_limits.order_key(older, NOW),
                        song_limits.order_key(capped, NOW))
        same_at_b = dict(young, queue_item_id="b")
        same_at_a = dict(young, queue_item_id="a")
        self.assertLess(song_limits.order_key(same_at_a, NOW),
                        song_limits.order_key(same_at_b, NOW))


class QueueTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_state = queue_svc.STATE
        self.old_log = queue_svc.log
        self.old_affinity_file = affinity.FILE
        self.old_affinity_lock = affinity.LOCK_FILE
        queue_svc.STATE = os.path.join(self.tmp.name, "queue.json")
        affinity.FILE = os.path.join(self.tmp.name, "affinity.json")
        affinity.LOCK_FILE = os.path.join(self.tmp.name, "affinity.lock")
        queue_svc.log = type("FakeLog", (), {name: lambda *args, **kwargs: None
                                           for name in ("debug", "info", "warning", "error")})()
        queue_svc.song_limits.reset()
        with queue_svc._lock:
            queue_svc._queue = []
            queue_svc._current = None
            queue_svc._RETRYING.clear()
            queue_svc._REQUEST_TIMES.clear()
            queue_svc._ADMISSION_RESULTS.clear()
        queue_svc._wake()

    def tearDown(self):
        with queue_svc._lock:
            queue_svc._queue = []
            queue_svc._current = None
            queue_svc._RETRYING.clear()
            queue_svc._REQUEST_TIMES.clear()
            queue_svc._ADMISSION_RESULTS.clear()
        queue_svc.STATE = self.old_state
        queue_svc.log = self.old_log
        affinity.FILE = self.old_affinity_file
        affinity.LOCK_FILE = self.old_affinity_lock
        self.tmp.cleanup()

    def submit(self, song, user, **kwargs):
        return queue_svc.submit(song, user, kwargs.pop("source", "douyin"),
                                kwargs.pop("priority", 0), kwargs.pop("mode", "original"), **kwargs)

    def test_low_load_same_song_from_different_viewers_is_not_swallowed(self):
        first = self.submit("同一首", "甲", command_id="cmd-1", viewer_key="v1")
        second = self.submit("同一首", "乙", command_id="cmd-2", viewer_key="v2")
        self.assertTrue(first["ok"], first)
        self.assertTrue(second["ok"], second)
        self.assertFalse(second.get("duplicate", False), second)
        self.assertEqual(len(queue_svc._queue), 2)

    def test_command_retry_is_idempotent_without_song_dedup(self):
        first = self.submit("同一首", "甲", command_id="cmd-stable", viewer_key="v1")
        repeated = self.submit("同一首", "甲", command_id="cmd-stable", viewer_key="v1")
        self.assertTrue(repeated["duplicate"])
        self.assertEqual(first["queue_item_id"], repeated["queue_item_id"])
        self.assertEqual(len(queue_svc._queue), 1)

    def test_submit_uses_fair_order_not_gift_price(self):
        self.submit("原曲", "观众", priority=100000, command_id="cmd-original")
        self.submit("翻唱", "观众", priority=0, mode="cover", command_id="cmd-cover")
        self.assertEqual([item["song"] for item in queue_svc._queue], ["翻唱", "原曲"])

    def test_ambient_same_song_retry_remains_allowed(self):
        first = self.submit("循环歌", "背景歌单", source="ambient", command_id="cmd-a1")
        second = self.submit("循环歌", "背景歌单", source="ambient", command_id="cmd-a2")
        self.assertFalse(first.get("duplicate", False))
        self.assertFalse(second.get("duplicate", False))
        self.assertEqual(len(queue_svc._queue), 2)

    def test_ambient_retries_do_not_inflate_viewer_request_rate(self):
        for index in range(20):
            self.submit(f"背景歌-{index}", "背景歌单", source="ambient",
                        command_id=f"ambient-rate-{index}")
        self.assertEqual(queue_svc._REQUEST_TIMES, [])


if __name__ == "__main__":
    unittest.main(verbosity=2)
