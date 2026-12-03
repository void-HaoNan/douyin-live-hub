from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import affinity


class AffinityMigrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_file = affinity.FILE
        self.old_lock = affinity.LOCK_FILE
        affinity.FILE = os.path.join(self.tmp.name, "affinity.json")
        affinity.LOCK_FILE = os.path.join(self.tmp.name, "affinity.lock")

    def tearDown(self):
        affinity.FILE = self.old_file
        affinity.LOCK_FILE = self.old_lock
        self.tmp.cleanup()

    def test_empty_database_roundtrip_preserves_all_viewer_facts(self):
        affinity.record("新昵称", "enter", uid="fake-uid", source="douyin", event_id="enter-1",
                        session_id="session-1", ts=1000.0)
        affinity.record("新昵称", "enter", uid="fake-uid", source="douyin", event_id="enter-2",
                        session_id="session-1", ts=1060.0)
        affinity.record("新昵称", "chat", uid="fake-uid", source="douyin", event_id="chat-1", ts=1120.0)
        affinity.record("新昵称", "gift", uid="fake-uid", value=12, source="douyin",
                        event_id="gift-1", ts=1180.0)
        affinity.record("新昵称", "song", uid="fake-uid", source="douyin", event_id="song-1", ts=1240.0)
        affinity.record("新昵称", "sing", uid="fake-uid", source="douyin", event_id="sing-1", ts=1300.0)
        with open(affinity.FILE, encoding="utf-8") as handle:
            before = json.load(handle)

        payload = affinity.export_payload()
        metadata = payload["memories"][0]["metadata"]
        for field in ("viewer_key", "name", "platform", "first", "last", "first_enter", "last_enter",
                      "days", "visits", "visit_count_known", "reentries", "chat", "gift_battery",
                      "songs", "sings", "enter_session", "last_day", "day_chat", "processed_event_ids"):
            self.assertIn(field, metadata, field)
        self.assertEqual(metadata["viewer_key"], "douyin:fake-uid")
        self.assertEqual(metadata["name"], "新昵称")

        with open(affinity.FILE, "w", encoding="utf-8") as handle:
            json.dump({}, handle)
        result = affinity.import_payload(payload)
        self.assertEqual(result["merged"], 1)
        self.assertEqual(result["conflicts"], [])
        with open(affinity.FILE, encoding="utf-8") as handle:
            after = json.load(handle)
        self.assertEqual(after, before)
        replay = affinity.record("新昵称", "chat", uid="fake-uid", source="douyin",
                                 event_id="chat-1", ts=1400.0)
        self.assertTrue(replay["duplicate_event"])
        self.assertEqual(replay["chat"], 1)

    def test_legacy_row_without_viewer_key_conflicts_without_nickname_merge_or_fake_last(self):
        original = {"name": "同名观众", "last": 123.0, "score": 8.0, "chat": 4}
        with open(affinity.FILE, "w", encoding="utf-8") as handle:
            json.dump({"douyin:real-uid": original}, handle)
        legacy = {"memories": [{"metadata": {"user": "同名观众", "platform": "douyin",
                                               "score": 99.0, "chat": 99}}]}
        result = affinity.import_payload(legacy)
        self.assertEqual(result["merged"], 0)
        self.assertEqual(len(result["conflicts"]), 1)
        with open(affinity.FILE, encoding="utf-8") as handle:
            data = json.load(handle)
        self.assertEqual(data, {"douyin:real-uid": original})
        self.assertNotIn("同名观众", data)
        self.assertEqual(data["douyin:real-uid"]["last"], 123.0)


if __name__ == "__main__":
    unittest.main()
