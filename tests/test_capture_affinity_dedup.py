from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bili_source
import capture_ws


class FakeAffinity:
    def __init__(self):
        self.calls = []
        self.duplicate_ids = set()

    def record(self, user, kind, uid="", value=0, source="douyin", *, viewer_key="",
               event_id="", session_id="", ts=None, **_legacy):
        self.calls.append({"user": user, "kind": kind, "uid": uid, "value": value,
                           "source": source, "viewer_key": viewer_key,
                           "event_id": event_id, "session_id": session_id, "ts": ts})
        duplicate = event_id in self.duplicate_ids
        return {"known": bool(uid), "viewer_key": viewer_key or f"{source}:{uid}",
                "event_id": event_id, "session_id": session_id, "duplicate_event": duplicate,
                "accepted_enter": kind == "enter" and not duplicate,
                "is_first_visit": False, "visit_count_known": True, "visits": 1,
                "first_enter": ts, "last_enter": ts, "days": 1, "chat": 0,
                "gift_battery": 0, "songs": 0, "sings": 0, "score": 0, "name": user}


class CaptureAffinityTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.events = os.path.join(self.tmp.name, "events.jsonl")
        self.fake = FakeAffinity()
        capture_ws._EVENT_DEDUP = capture_ws.EventDeduplicator()
        bili_source._EVENT_DEDUP = bili_source.EventDeduplicator()

    def tearDown(self):
        self.tmp.cleanup()

    def rows(self, name="events.jsonl"):
        path = os.path.join(self.tmp.name, name)
        if not os.path.exists(path):
            return []
        with open(path, encoding="utf-8") as handle:
            return [json.loads(line) for line in handle if line.strip()]

    def test_douyin_records_affinity_before_same_event_write(self):
        old = capture_ws.EVENTS, capture_ws.affinity
        capture_ws.EVENTS, capture_ws.affinity = self.events, self.fake
        try:
            capture_ws._write_event({"type": "chat", "nickname": "虚构观众", "user_id": "u-1",
                                     "text": "你好", "ts": 100.0}, "native-1")
        finally:
            capture_ws.EVENTS, capture_ws.affinity = old
        self.assertEqual(len(self.fake.calls), 1)
        self.assertEqual(self.fake.calls[0]["event_id"], "douyin:chat:native-1")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["affinity"]["event_id"], "douyin:chat:native-1")
        self.assertEqual(rows[0]["affinity"], rows[0]["affinity"] | {})

    def test_douyin_persistent_duplicate_and_ambiguous_do_not_record(self):
        old = capture_ws.EVENTS, capture_ws.affinity
        capture_ws.EVENTS, capture_ws.affinity = self.events, self.fake
        capture_ws._EVENT_DEDUP = capture_ws.EventDeduplicator()
        try:
            capture_ws._write_event({"type": "chat", "nickname": "虚构观众", "user_id": "u-1",
                                     "text": "你好", "event_id": "native-same"}, "native-1")
            self.fake.duplicate_ids.add("douyin:chat:native-1")
            capture_ws._EVENT_DEDUP = capture_ws.EventDeduplicator()
            capture_ws._write_event({"type": "chat", "nickname": "虚构观众", "user_id": "u-1",
                                     "text": "你好", "event_id": "native-same"}, "native-1")
            self.assertEqual(len(self.rows()), 1)
            self.assertEqual(len(self.fake.calls), 2)
            ambiguous = capture_ws.EventDeduplicator()
            ambiguous.mark({"event_id": "x", "dedup_status": "hash"})
            with mock.patch.object(capture_ws, "_EVENT_DEDUP", ambiguous):
                capture_ws._write_event({"type": "chat", "nickname": "虚构观众", "user_id": "u-1",
                                         "text": "歧义", "event_id": "x", "dedup_status": "hash"})
        finally:
            capture_ws.EVENTS, capture_ws.affinity = old
        self.assertEqual(len(self.fake.calls), 2)
        self.assertEqual(len(self.rows("ambiguous_events.jsonl")), 1)

    def test_douyin_enter_has_stable_session_and_no_nickname_ten_minute_drop(self):
        old = capture_ws.EVENTS, capture_ws.affinity
        capture_ws.EVENTS, capture_ws.affinity = self.events, self.fake
        try:
            fetcher = object.__new__(capture_ws.RelayFetcher)
            from types import SimpleNamespace
            message = SimpleNamespace(user=SimpleNamespace(nick_name="同名", id=1, id_str="", sec_uid=""),
                                      common=SimpleNamespace(msg_id=1))
            with mock.patch("protobuf.douyin.MemberMessage") as member:
                member.return_value.parse.return_value = message
                fetcher._parseMemberMsg(b"one")
                message.common.msg_id = 2
                fetcher._parseMemberMsg(b"two")
        finally:
            capture_ws.EVENTS, capture_ws.affinity = old
        rows = self.rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["session_id"], rows[1]["session_id"])
        self.assertTrue(rows[0]["session_id"])
        self.assertEqual([call["session_id"] for call in self.fake.calls],
                         [rows[0]["session_id"], rows[1]["session_id"]])

    def test_bili_records_affinity_before_same_event_write(self):
        old = bili_source.EVENTS, bili_source.affinity_svc
        bili_source.EVENTS, bili_source.affinity_svc = self.events, self.fake
        try:
            verdict = bili_source._append({"type": "enter", "nickname": "虚构观众", "user_id": "u-2"},
                                          "native-2")
        finally:
            bili_source.EVENTS, bili_source.affinity_svc = old
        self.assertEqual(verdict, "new")
        self.assertEqual(self.fake.calls[0]["source"], "bilibili")
        self.assertTrue(self.fake.calls[0]["session_id"])
        rows = self.rows()
        self.assertEqual(rows[0]["affinity"]["event_id"], "bilibili:enter:native-2")
        self.assertEqual(rows[0]["session_id"], self.fake.calls[0]["session_id"])

    def assert_neutral_affinity(self, snap):
        self.assertFalse(snap["known"])
        self.assertFalse(snap["visit_count_known"])
        self.assertIsNone(snap["visits"])
        self.assertFalse(snap["accepted_enter"])
        self.assertFalse(snap["is_first_visit"])

    def test_douyin_keeps_event_with_neutral_snapshot_when_affinity_write_fails(self):
        broken = type("BrokenAffinity", (), {"record": lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("fake affinity disk failure"))})()
        old = capture_ws.EVENTS, capture_ws.affinity
        capture_ws.EVENTS, capture_ws.affinity = self.events, broken
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                verdict = capture_ws._write_event(
                    {"type": "enter", "nickname": "虚构观众", "user_id": "u-1"}, "native-fail")
        finally:
            capture_ws.EVENTS, capture_ws.affinity = old
        self.assertEqual(verdict, "new")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assert_neutral_affinity(rows[0]["affinity"])
        self.assertIn("好感度", output.getvalue())

    def test_bili_keeps_event_with_neutral_snapshot_when_affinity_write_fails(self):
        broken = type("BrokenAffinity", (), {"record": lambda *_args, **_kwargs: (_ for _ in ()).throw(
            OSError("fake affinity disk failure"))})()
        old = bili_source.EVENTS, bili_source.affinity_svc
        bili_source.EVENTS, bili_source.affinity_svc = self.events, broken
        output = io.StringIO()
        try:
            with contextlib.redirect_stdout(output):
                verdict = bili_source._append(
                    {"type": "enter", "nickname": "虚构观众", "user_id": "u-2"}, "native-fail")
        finally:
            bili_source.EVENTS, bili_source.affinity_svc = old
        self.assertEqual(verdict, "new")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assert_neutral_affinity(rows[0]["affinity"])
        self.assertIn("好感度", output.getvalue())


if __name__ == "__main__":
    unittest.main()
