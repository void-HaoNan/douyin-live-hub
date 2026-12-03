from __future__ import annotations

import json
import logging
import os
import time

from lib.identity import new_id

SILENT_KINDS = {"balance", "balance_refresh", "rate_limit", "balance_batch"}
_SINK = None


def set_sink(sink) -> None:
    global _SINK
    _SINK = sink


def failure_text(balance: dict) -> str:
    available = int(balance.get("available") or 0)
    reserved = int(balance.get("reserved") or 0)
    return f"本次唱歌未成功，没有消耗次数；当前剩余 {available} 次，另有 {reserved} 次正在排队。"


def publish(kind, text, viewer_key="", command_id="", queue_item_id="", speak=False) -> dict:
    kind = str(kind or "").strip()
    if not kind:
        raise ValueError("通知类型不能为空")
    notice = {
        "notice_id": new_id("notice"),
        "type": "notice",
        "kind": kind,
        "text": str(text or ""),
        "viewer_key": str(viewer_key or ""),
        "command_id": str(command_id or ""),
        "queue_item_id": str(queue_item_id or ""),
        "speak": bool(speak) and kind not in SILENT_KINDS,
        "ts": time.time(),
    }
    data_dir = os.environ.get("PYMSS_DATA_DIR") or os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data")
    os.makedirs(data_dir, exist_ok=True)
    line = json.dumps(notice, ensure_ascii=False, separators=(",", ":")) + "\n"
    with open(os.path.join(data_dir, "notices.jsonl"), "a", encoding="utf-8") as handle:
        handle.write(line)
    if _SINK is not None:
        try:
            _SINK(notice)
        except Exception as error:  # noqa: BLE001 - 展示失败不能回滚业务结果
            logging.getLogger(__name__).warning("通知订阅回调失败：%s", error)
    return notice
