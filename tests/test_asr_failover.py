"""识别换后端：主后端失败后冷却，下一次自动换一家（离线，不联网）。"""
from __future__ import annotations

import pathlib
import sys

import numpy as np

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def main() -> int:
    import asr_upload as A
    A._recognize_routed = lambda samples: None   # 本用例只测老路径

    calls = []
    A._FAILOVER.update({"key": "", "at": 0.0})            # 清掉上一次测试的状态
    A._conn = lambda: {"id": "doubao", "type": "doubao_asr_file"}
    A._next_conn = lambda cur: {"id": "mimo", "type": "mimo_stt_api"}

    def boom(conn, wav):
        raise TimeoutError("模拟豆包超时")

    A._recognize_doubao = boom
    A._recognize_mimo = lambda conn, wav: (calls.append("mimo") or "小米识别结果")
    samples = np.zeros(16000, dtype="float32")

    failures = []
    # 2026-11-14 改成「失败立刻换一家」：第一次调用就该直接拿到备用后端的结果，
    # 不再先抛错让上层重试（腾讯一句话识别没额度时会白等一轮）。
    text = A.recognize(samples)
    if text != "小米识别结果":
        failures.append(f"第一次没换到备用后端：{text!r}")
    if "mimo" not in calls:
        failures.append("没调用备用后端")

    if not A._FAILOVER["key"]:
        failures.append("失败后没记冷却标记")

    text = A.recognize(samples)
    if text != "小米识别结果":
        failures.append(f"冷却后再调用没走备用后端：{text!r}")
    if calls != ["mimo", "mimo"]:
        failures.append(f"备用后端调用次数不对（应两次都走 mimo）：{calls}")

    A._FAILOVER.update({"key": "", "at": 0.0})
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("识别换后端测试通过：主后端超时 → 立刻换 mimo → 冷却后继续走 mimo")
    return 0


if __name__ == "__main__":
    sys.exit(main())
