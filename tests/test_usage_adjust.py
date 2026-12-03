"""手动校正余额的回归测试：只改余额，不动观测消费/充值。"""
import hashlib
import os
import shutil
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from lib import usage

SOURCE_DB = os.path.join(ROOT, "data", "usage.db")


def _sha(path: str):
    try:
        with open(path, "rb") as handle:
            return hashlib.sha256(handle.read()).hexdigest()
    except FileNotFoundError:
        return None


def main() -> int:
    failures = []
    source_before = _sha(SOURCE_DB)
    tmp = tempfile.mkdtemp(prefix="dsh-adjust-")
    old_data_dir, old_db_path = usage.DATA_DIR, usage.DB_PATH
    usage.DATA_DIR = tmp
    usage.DB_PATH = os.path.join(tmp, "usage.db")
    usage._INIT["done"] = False

    usage.record_balance(100.0)
    before = usage.balance_state()
    spend_before = float(before.get("observed_spend") or 0.0)
    topup_before = float(before.get("observed_topup") or 0.0)

    result = usage.adjust_balance(84.87, "充值后核对")
    if not result.get("ok"):
        failures.append(f"校正返回失败：{result}")
    if abs(float(result.get("previous") or 0) - 100.0) > 1e-6:
        failures.append(f"上一个余额记错了：{result.get('previous')}")

    after = usage.balance_state()
    if abs(float(after.get("total") or 0) - 84.87) > 1e-6:
        failures.append(f"余额没更新：{after.get('total')}")
    if abs(float(after.get("observed_spend") or 0.0) - spend_before) > 1e-9:
        failures.append(
            f"校正不该改动观测消费：{spend_before:.4f} → {after.get('observed_spend')}")
    if abs(float(after.get("observed_topup") or 0.0) - topup_before) > 1e-9:
        failures.append(
            f"校正不该算成充值：{topup_before:.4f} → {after.get('observed_topup')}")

    if _sha(SOURCE_DB) != source_before:
        failures.append(f"测试写到源码 data/usage.db：{SOURCE_DB}")

    usage.DATA_DIR, usage.DB_PATH = old_data_dir, old_db_path
    usage._INIT["done"] = False
    shutil.rmtree(tmp, ignore_errors=True)

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 余额校正：余额更新、观测消费与充值都不受影响")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
