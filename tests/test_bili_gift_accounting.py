from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import bili_source
import privilege

SOURCE_PRIVILEGES = os.path.join(ROOT, "data", "privileges.json")


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def varint(value: int) -> bytes:
    out = bytearray()
    while True:
        part = value & 0x7F
        value >>= 7
        out.append(part | (0x80 if value else 0))
        if not value:
            return bytes(out)


def field(number: int, value) -> bytes:
    if isinstance(value, bytes):
        return varint(number << 3 | 2) + varint(len(value)) + value
    if isinstance(value, str):
        return field(number, value.encode("utf-8"))
    return varint(number << 3) + varint(int(value))


def main() -> int:
    failures = []
    source_before = _sha(SOURCE_PRIVILEGES)
    gift_block = field(1, 99) + field(2, "测试礼物") + field(3, 3) + field(5, 100)
    top = field(1, 12345) + field(2, "测试观众") + field(6, gift_block)
    payload = {"data": {"data": {"pb": base64.b64encode(top).decode("ascii")}}}
    affinity_calls = []
    original_battery = bili_source.gift_unit.battery_of
    original_affinity = bili_source.affinity_svc
    original_events = bili_source.EVENTS
    bili_source.gift_unit.battery_of = lambda _name, gold=0: max(1, int(gold) // 100)
    bili_source.affinity_svc = type("Affinity", (), {
        "record": lambda _self, name, kind, uid="", value=0, source="douyin", **kwargs: (
            affinity_calls.append({"name": name, "kind": kind, "amount": value,
                                   "platform": source, "uid": uid}) or {"duplicate_event": False})
    })()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bili_source.EVENTS = os.path.join(tmp, "events.jsonl")
            bili_source.BiliSource(1)._handle_gift_v2(payload)
            with open(bili_source.EVENTS, encoding="utf-8") as handle:
                rows = [json.loads(line) for line in handle if line.strip()]
    finally:
        bili_source.gift_unit.battery_of = original_battery
        bili_source.affinity_svc = original_affinity
        bili_source.EVENTS = original_events

    if len(rows) != 1:
        failures.append(f"应写入一条礼物事件：{rows}")
        row = {}
    else:
        row = rows[0]
    if row.get("price") != 1 or row.get("unit_value") != 1:
        failures.append(f"单价必须为 1，不能重复乘数量：{row}")
    if row.get("quantity") != 3 or row.get("total_value") != 3:
        failures.append(f"数量和总价必须为 3/3：{row}")
    if row.get("user_id") != "12345" or row.get("viewer_key") != "bilibili:12345":
        failures.append(f"礼物身份必须带 UID：{row}")
    if not row.get("event_id"):
        failures.append(f"礼物必须有事件 ID：{row}")
    if len(affinity_calls) != 1 or affinity_calls[0]["amount"] != 3:
        failures.append(f"好感度也只能记一次总价：{affinity_calls}")

    affinity_calls.clear()
    bili_source.affinity_svc = type("Affinity", (), {
        "record": lambda _self, name, kind, uid="", value=0, source="douyin", **kwargs: (
            affinity_calls.append({"name": name, "kind": kind, "amount": value,
                                   "platform": source, "uid": uid}) or {"duplicate_event": False})
    })()
    original_events = bili_source.EVENTS
    try:
        with tempfile.TemporaryDirectory() as tmp:
            bili_source.EVENTS = os.path.join(tmp, "events.jsonl")
            guard = {"username": "舰长观众", "uid": 54321, "guard_level": 3,
                     "num": 2, "price": 198}
            original_privileges = privilege.FILE
            privilege.FILE = os.path.join(tmp, "privileges.json")
            try:
                bili_source.BiliSource(1)._handle_guard({"data": {"data": guard}})
            finally:
                privilege.FILE = original_privileges
            with open(bili_source.EVENTS, encoding="utf-8") as handle:
                guard_rows = [json.loads(line) for line in handle if line.strip()]
    finally:
        bili_source.EVENTS = original_events
        bili_source.affinity_svc = original_affinity
    guard_row = guard_rows[0] if guard_rows else {}
    if guard_row.get("unit_value") != 1980 or guard_row.get("total_value") != 3960:
        failures.append(f"两个月舰长应为 1980×2=3960：{guard_row}")
    if len(affinity_calls) != 1 or affinity_calls[0]["amount"] != 3960:
        failures.append(f"大航海好感度也应按两个月计算：{affinity_calls}")

    if _sha(SOURCE_PRIVILEGES) != source_before:
        failures.append(f"测试写到源码 data/privileges.json：{SOURCE_PRIVILEGES}")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("B站礼物测试通过：单价 / 数量 / 总价 / UID / 好感度")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
