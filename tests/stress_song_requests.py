from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import queue_svc
from lib import song_limits


class SongRequestStressTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_state = queue_svc.STATE
        self.old_log = queue_svc.log
        queue_svc.STATE = os.path.join(self.tmp.name, "queue.json")
        queue_svc.log = type("FakeLog", (), {name: lambda *args, **kwargs: None
                                           for name in ("debug", "info", "warning", "error")})()
        song_limits.reset()
        with queue_svc._lock:
            queue_svc._queue = []
            queue_svc._current = None
            queue_svc._RETRYING.clear()
            queue_svc._REQUEST_TIMES.clear()
            queue_svc._ADMISSION_RESULTS.clear()

    def tearDown(self):
        with queue_svc._lock:
            queue_svc._queue = []
            queue_svc._current = None
            queue_svc._RETRYING.clear()
            queue_svc._REQUEST_TIMES.clear()
            queue_svc._ADMISSION_RESULTS.clear()
        queue_svc.STATE = self.old_state
        queue_svc.log = self.old_log
        self.tmp.cleanup()

    def test_concurrent_flood_is_bounded_and_command_retries_are_idempotent(self):
        results = []
        errors = []
        barrier = threading.Barrier(24)
        result_lock = threading.Lock()

        def request(index):
            try:
                barrier.wait(timeout=5)
                viewer = index % 8
                result = queue_svc.submit(
                    f"压力歌-{index % 20}", f"观众-{viewer}", "douyin", 999999,
                    "original", command_id=f"stress-command-{index}",
                    queue_item_id=f"stress-queue-{index}", viewer_key=f"viewer-{viewer}")
                with result_lock:
                    results.append(result)
            except Exception as error:  # noqa: BLE001 - 压测必须汇总所有线程异常
                with result_lock:
                    errors.append(error)

        threads = [threading.Thread(target=request, args=(index,)) for index in range(24)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
        self.assertFalse(errors, errors)
        self.assertTrue(all(not thread.is_alive() for thread in threads))
        self.assertEqual(len(results), 24)
        accepted = [result for result in results if result.get("ok") and not result.get("duplicate")]
        self.assertLessEqual(len(accepted), song_limits.QUEUE_LIMIT)
        self.assertLessEqual(len(queue_svc._queue), song_limits.QUEUE_LIMIT)
        per_viewer = {}
        for item in queue_svc._queue:
            key = item["viewer_key"]
            per_viewer[key] = per_viewer.get(key, 0) + 1
        self.assertTrue(all(count <= 2 for count in per_viewer.values()), per_viewer)
        self.assertTrue(all(result.get("reason") for result in results if not result.get("ok")))
        self.assertTrue(all(result.get("retry_condition") for result in results
                            if not result.get("ok")))

        snapshot = list(queue_svc._queue)
        retries = [queue_svc.submit(
            f"压力歌-{index % 20}", f"观众-{index % 8}", "douyin", 0,
            "original", command_id=f"stress-command-{index}",
            queue_item_id=f"stress-queue-{index}", viewer_key=f"viewer-{index % 8}")
            for index in range(24)]
        self.assertTrue(all(result.get("duplicate") for result in retries))
        self.assertEqual(queue_svc._queue, snapshot)

    def test_low_load_distinct_viewers_can_share_a_song(self):
        results = [queue_svc.submit("共同点的歌", f"观众-{index}", "douyin", 0,
                                    "original", command_id=f"low-{index}",
                                    viewer_key=f"low-viewer-{index}")
                   for index in range(3)]
        self.assertTrue(all(result.get("ok") and not result.get("duplicate")
                            for result in results), results)
        self.assertEqual(len(queue_svc._queue), 3)


if __name__ == "__main__":
    unittest.main(verbosity=2)
