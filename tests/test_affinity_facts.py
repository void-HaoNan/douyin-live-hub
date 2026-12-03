from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import affinity


def at(day: str, hour: int = 12) -> float:
    return dt.datetime.strptime(f"{day} {hour}:00:00", "%Y-%m-%d %H:%M:%S").timestamp()


class AffinityFactsTest(unittest.TestCase):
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

    def record(self, name="观众", kind="enter", uid="u-1", event_id="e-1", **kwargs):
        return affinity.record(name, kind, uid=uid, source="douyin", event_id=event_id, **kwargs)

    def test_same_name_different_uid_and_rename_do_not_merge(self):
        first = self.record(name="旧名字", uid="u-1", event_id="enter-1", session_id="s-1", ts=at("2026-01-01"))
        other = self.record(name="旧名字", uid="u-2", event_id="enter-2", session_id="s-1", ts=at("2026-01-01"))
        renamed = self.record(name="新名字", kind="chat", uid="u-1", event_id="chat-1", ts=at("2026-01-01"))
        self.assertEqual(first["viewer_key"], "douyin:u-1")
        self.assertEqual(other["viewer_key"], "douyin:u-2")
        self.assertEqual(other["visits"], 1)
        self.assertEqual(renamed["name"], "新名字")
        self.assertEqual(renamed["visits"], 1)
        self.assertEqual(affinity.snapshot("任意昵称", "douyin", "u-2")["name"], "旧名字")
        self.assertFalse(affinity.snapshot("旧名字", "douyin", "")["known"])

    def test_enter_session_reentry_new_session_and_cross_day(self):
        first = self.record(event_id="e-1", session_id="s-1", ts=at("2026-01-01", 8))
        again = self.record(event_id="e-2", session_id="s-1", ts=at("2026-01-01", 9))
        new_session = self.record(event_id="e-3", session_id="s-2", ts=at("2026-01-01", 10))
        next_day = self.record(event_id="e-4", session_id="s-2", ts=at("2026-01-02", 8))
        self.assertTrue(first["is_first_visit"])
        self.assertTrue(first["accepted_enter"])
        self.assertEqual(first["visits"], 1)
        self.assertFalse(again["is_first_visit"])
        self.assertFalse(again["accepted_enter"])
        self.assertEqual((again["visits"], again["reentries"]), (1, 1))
        self.assertEqual(new_session["visits"], 2)
        self.assertTrue(new_session["accepted_enter"])
        self.assertEqual(next_day["visits"], 3)
        self.assertEqual(next_day["days"], 2)
        self.assertEqual(next_day["first_enter"], first["first_enter"])
        self.assertEqual(next_day["last_enter"], at("2026-01-02", 8))

    def test_persistent_event_dedup_survives_module_reload(self):
        first = self.record(kind="chat", event_id="chat-1", ts=at("2026-01-01"))
        duplicate = self.record(kind="chat", event_id="chat-1", ts=at("2026-01-01"))
        self.assertEqual(first["chat"], 1)
        self.assertTrue(duplicate["duplicate_event"])
        self.assertEqual(duplicate["chat"], 1)
        self.assertEqual(duplicate["score"], first["score"])

    def test_event_dedup_and_facts_use_one_atomic_viewer_save(self):
        from lib import jsonio

        real_write = jsonio.write_json
        with mock.patch.object(jsonio, "write_json", wraps=real_write) as write:
            self.record(kind="chat", event_id="atomic-1", ts=at("2026-01-01"))
        self.assertEqual(write.call_count, 1)
        self.assertEqual(write.call_args.args[0], affinity.FILE)
        with open(affinity.FILE, encoding="utf-8") as handle:
            item = json.load(handle)["douyin:u-1"]
        self.assertEqual(item["processed_event_ids"], ["atomic-1"])
        self.assertEqual(item["chat"], 1)

    def test_corrupt_existing_file_fails_instead_of_being_overwritten(self):
        with open(affinity.FILE, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        with self.assertRaises(json.JSONDecodeError):
            self.record(kind="chat", event_id="after-corrupt", ts=at("2026-01-01"))
        with open(affinity.FILE, encoding="utf-8") as handle:
            self.assertEqual(handle.read(), "{broken")

    def test_chat_fact_is_not_lost_after_daily_score_cap(self):
        for index in range(201):
            snap = self.record(kind="chat", event_id=f"chat-{index}", ts=at("2026-01-01"))
        self.assertEqual(snap["chat"], 201)
        self.assertEqual(snap["score"], 100.0)

    def test_legacy_visits_are_unknown_and_hint_is_neutral(self):
        with open(affinity.FILE, "w", encoding="utf-8") as handle:
            json.dump({"douyin:old": {"name": "旧档案", "visits": 99, "first": at("2026-01-01"),
                                      "days": 1, "chat": 2, "score": 1,
                                      "processed_event_ids": None}}, handle)
        snap = affinity.snapshot("旧档案", "douyin", "old")
        hint = affinity.hint_for("旧档案", "douyin", "old")
        self.assertTrue(snap["known"])
        self.assertFalse(snap["visit_count_known"])
        self.assertIsNone(snap["visits"])
        self.assertIsNone(snap["first_enter"])
        self.assertNotIn("头一回", hint)
        self.assertNotIn("进过", hint)
        entered = self.record(name="旧档案", uid="old", event_id="new-enter", session_id="s-1", ts=at("2026-01-02"))
        self.assertFalse(entered["is_first_visit"])
        self.assertFalse(entered["visit_count_known"])
        self.assertIsNone(entered["visits"])
        self.assertEqual(entered["last_enter"], at("2026-01-02"))

    def test_hint_does_not_treat_chat_activity_as_a_visit(self):
        today = dt.datetime.now().strftime("%Y-%m-%d")
        self.record(kind="chat", event_id="chat-only", ts=at(today))
        hint = affinity.hint_for("观众", "douyin", "u-1")
        self.assertNotIn("今天已经来过", hint)
        self.assertNotIn("头一回", hint)
        self.record(kind="enter", event_id="second-active-day", session_id="s-2", ts=at(today) + 86400)
        next_hint = affinity.hint_for("观众", "douyin", "u-1")
        self.assertNotIn("上次来", next_hint)
        self.assertIn("活跃 2 天", next_hint)

    def test_song_and_sing_fields_are_recorded(self):
        song = self.record(kind="song", event_id="song-1", ts=at("2026-01-01"))
        sing = self.record(kind="sing", event_id="sing-1", ts=at("2026-01-01"))
        self.assertEqual((song["songs"], song["sings"]), (1, 0))
        self.assertEqual((sing["songs"], sing["sings"]), (1, 1))

    def test_write_failure_is_propagated(self):
        with mock.patch.object(affinity, "_save", side_effect=OSError("disk full")), \
                self.assertRaisesRegex(OSError, "disk full"):
            self.record(kind="chat", event_id="chat-1", ts=at("2026-01-01"))

    def test_welcome_item_and_hint_share_one_snapshot(self):
        import asyncio

        import hub_handlers_screen

        request = type("Request", (), {"query": {"user": "观众", "platform": "douyin", "uid": "u-1"}})()
        item = {"name": "观众", "days": 1, "chat": 1, "level": "陌生"}
        with mock.patch.object(affinity, "snapshot", return_value=item) as snapshot, \
                mock.patch.object(affinity, "hint_for", return_value="（提示）") as hint:
            response = asyncio.run(hub_handlers_screen.handle_affinity(request))
        snapshot.assert_called_once_with("观众", "douyin", "u-1")
        self.assertIs(hint.call_args.kwargs["item"], item)
        self.assertEqual(json.loads(response.body)["hint"], "（提示）")

    def test_cross_process_read_modify_write_lock(self):
        code = """
import os, sys
sys.path.insert(0, sys.argv[1])
import affinity
affinity.FILE = sys.argv[2]
affinity.LOCK_FILE = sys.argv[3]
for i in range(10):
    affinity.record('并发观众', 'chat', uid='concurrent', source='douyin',
                    event_id=f'{sys.argv[4]}-{i}', ts=1767225600 + i)
"""
        workers = [subprocess.Popen([sys.executable, "-c", code, ROOT, affinity.FILE,
                                     affinity.LOCK_FILE, str(index)],
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                   for index in range(4)]
        for worker in workers:
            stdout, stderr = worker.communicate(timeout=30)
            self.assertEqual(worker.returncode, 0, (stdout + stderr).decode("utf-8", "replace"))
        snap = affinity.snapshot("并发观众", "douyin", "concurrent")
        self.assertEqual(snap["chat"], 40)


if __name__ == "__main__":
    unittest.main()
