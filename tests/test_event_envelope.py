from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)


def main() -> int:
    failures = []
    try:
        from lib.event_envelope import EventDeduplicator, normalize_event
    except ImportError as error:
        print(f"FAIL 事件模块尚不可导入：{type(error).__name__}: {error}")
        return 1

    gift = normalize_event({
        "type": "gift", "source": "bilibili", "uid": "u1", "nickname": "观众",
        "gift": "花", "unit_value": 5, "count": 3,
    }, "native-1")
    if gift["total_value"] != 15:
        failures.append(f"5×3 应为 15：{gift}")
    if gift["unit_value"] != 5 or gift["quantity"] != 3:
        failures.append(f"单价和数量必须分开：{gift}")
    if gift["viewer_key"] != "bilibili:u1":
        failures.append(f"观众身份错误：{gift}")
    if gift["event_id"] != "bilibili:gift:native-1":
        failures.append(f"原生事件 ID 错误：{gift}")

    for count, expected in ((1, 5), (3, 15), (25, 125)):
        row = normalize_event({"type": "gift", "source": "bilibili", "uid": "u1",
                               "gift": "花", "unit_value": 5, "count": count}, f"n-{count}")
        if row["total_value"] != expected:
            failures.append(f"数量 {count} 的总价应为 {expected}：{row}")

    legacy = normalize_event({"type": "gift", "source": "douyin", "uid": "u2",
                              "gift": "花", "price": 10, "count": 2}, "d-1")
    if legacy["total_value"] != 20 or legacy["price"] != 10:
        failures.append(f"旧单价字段不得被重复乘数量：{legacy}")

    dedup = EventDeduplicator()
    if dedup.mark(gift) != "new" or dedup.mark(gift) != "duplicate":
        failures.append("相同原生事件重放应判为 duplicate")
    changed = dict(gift, total_value=999)
    try:
        dedup.mark(changed)
    except ValueError:
        pass
    else:
        failures.append("同一原生 ID 内容冲突时必须报错")

    anonymous = normalize_event({"type": "gift", "source": "bilibili", "uid": "u3",
                                 "gift": "花", "unit_value": 1, "count": 1})
    other = EventDeduplicator()
    if other.mark(anonymous) != "new" or other.mark(anonymous) != "ambiguous":
        failures.append("无原生 ID 的完全相同事件无法区分，应进入 ambiguous")
    independent = normalize_event({"type": "gift", "source": "bilibili", "uid": "u3",
                                   "gift": "花", "unit_value": 1, "count": 1}, "another")
    if other.mark(independent) != "new":
        failures.append("不同原生 ID 的同类礼物必须全部保留")

    for item in failures:
        print("FAIL", item)
    if failures:
        return 1
    print("事件测试通过：数量 / 身份 / 原生幂等 / 歧义待核对")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
