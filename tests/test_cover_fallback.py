from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))

from test_song_service import FakeQueue, event

from lib.song_ledger import SongLedger
from song_service import SongService


def main() -> int:
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        ledger = SongLedger(Path(tmp) / "fallback.db")
        ledger.credit_gift({"event_id": "gift-cover", "viewer_key": "douyin:u1",
                            "unit_value": 10, "quantity": 1}, 10)
        queue = FakeQueue(ready=False)
        settings = {"song.require_gift": True, "song.cost": 10, "song.moderator_free": False}
        result = SongService(ledger, queue, settings).submit_event(event("唱 晴天", "cover-fallback"))
        if not result.get("ok") or not result.get("fallback"):
            failures.append(f"翻唱不可用应明确降级：{result}")
        if result.get("mode") != "original" or queue.calls[-1]["mode"] != "original":
            failures.append(f"降级后必须播放原曲：{result}")
        if not result.get("fallback_reason"):
            failures.append(f"降级必须带原因：{result}")
        if result["balance"] != {"available": 1, "reserved": 0, "remainder": 0}:
            failures.append(f"降级不得冻结或消耗次数：{result['balance']}")

        import hub_handlers_media

        class Request:
            async def json(self, loads=None):
                return {"text": "唱 晴天", "source": "douyin", "viewer_key": "douyin:u1"}

        with mock.patch("song_service.submit_request", return_value=result):
            response = asyncio.run(hub_handlers_media.handle_song_request(Request()))
            body = json.loads(response.text)
        if not body.get("fallback") or body.get("mode") != "original":
            failures.append(f"HTTP 响应缺少降级标记：{body}")
        if not body.get("fallback_reason"):
            failures.append(f"HTTP 响应缺少降级原因：{body}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("唱歌降级测试通过：能力判断 / 原曲 / 不扣次数 / HTTP 标记")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
