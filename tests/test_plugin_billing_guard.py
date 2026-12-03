"""记账守卫必须复位：结算成功后第二轮回复仍然要结算（以前的 bug 是第二条起永久失效）。

用真的插件 main.py 跑，账本和气泡都换成假的，只为验证标记的复位时机。
"""
import importlib.util
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from test_plugin_billing import PLUGIN_DIR, install_stubs


def load_plugin():
    path = os.path.join(PLUGIN_DIR, "main.py")
    if not os.path.isfile(path):
        return None
    install_stubs()
    if ROOT not in sys.path:
        sys.path.insert(0, ROOT)
    if PLUGIN_DIR not in sys.path:
        sys.path.insert(0, PLUGIN_DIR)
    spec = importlib.util.spec_from_file_location("plugin_billing_guard_under_test", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


class _FakeLedger:
    def __init__(self):
        self.polls = 0
        self.settles = 0
        self.pending = True
        self.cursor = 0

    def has_new_rows(self):
        self.polls += 1
        return self.pending

    def settle(self):
        self.settles += 1
        self.pending = False
        return "本句 ¥0.0021"


class _Fake:
    # 把两个等待时间压到 0，测试不用真等
    _bill_show_delay = 0.0
    _bill_verify_delay = 0.0

    def __init__(self, ledger):
        self.ledger = ledger
        self.config = {"caption_path": "", "usage_bubble": True}
        self.shown = []

    def _ledger(self):
        return self.ledger

    def _show_bill(self, text):
        self.shown.append(text)


def call_and_wait(module, fake, timeout=5.0):
    """跑一轮记账，等到账本真被结算一次（或超时）。"""
    before = fake.ledger.settles
    module.DouyinLiveAdapter._wait_usage_and_show(fake, timeout=timeout)
    deadline = time.time() + timeout + 5.0
    while time.time() < deadline:
        if fake.ledger.settles > before:
            time.sleep(0.15)      # 让 finally 里的复位先跑完
            return True
        time.sleep(0.02)
    return False


def main() -> int:
    module = load_plugin()
    if module is None:
        print(f"跳过：没找到插件 {PLUGIN_DIR}")
        return 0

    ledger = _FakeLedger()
    fake = _Fake(ledger)

    # 第一轮：有新账，结算一次
    if not call_and_wait(module, fake):
        print("失败：第一轮没结算")
        return 1

    # 窗口内再来一次：多段 send 的第二次，必须被忽略
    module.DouyinLiveAdapter._wait_usage_and_show(fake, timeout=1.0)
    time.sleep(0.2)
    if ledger.settles != 1:
        print(f"失败：窗口内重复调用又结算了，共 {ledger.settles} 次")
        return 1

    # 窗口外再来一次：结算成功后标记必须已经复位，否则这里会永久不结算
    fake._bill_done_at = 0.0
    ledger.pending = True
    if not call_and_wait(module, fake):
        print("失败：第二轮没结算（窗口结束后标记没复位）")
        return 1
    if ledger.settles != 2:
        print(f"失败：第二轮结算次数不对，settles={ledger.settles}")
        return 1

    # 气泡开关关掉时不许记账，也不许留下卡死的标记
    off = _Fake(_FakeLedger())
    off.config["usage_bubble"] = "false"
    module.DouyinLiveAdapter._wait_usage_and_show(off, timeout=1.0)
    time.sleep(0.2)
    if off.ledger.settles != 0:
        print("失败：usage_bubble=false 还在结算")
        return 1
    if getattr(off, "_bill_running", False):
        print("失败：usage_bubble=false 把标记留成了 True")
        return 1

    print(f"PASS 记账守卫：{ledger.settles} 轮各结算一次，窗口内去重，成功路径复位正常")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
