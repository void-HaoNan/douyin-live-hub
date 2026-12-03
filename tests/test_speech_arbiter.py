"""说话仲裁的规则测试：观众 > 麦克风 > 解说 > 空闲，能抢占、能续命、能释放、能到期。"""
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import speech_arbiter as arb


def reset():
    arb._STATE.update({"holder": "", "since": 0.0, "preempted": ""})


def main() -> int:
    failures = []

    # 1) 空的时候谁都能说
    reset()
    ok, pre = arb.claim("commentary")
    if not ok or pre:
        failures.append(f"空场应该直接拿到：ok={ok} preempted={pre}")

    # 2) 自己续命不算抢占
    ok, pre = arb.claim("commentary")
    if not (ok and not pre):
        failures.append(f"自己续命不该被当成抢占：ok={ok} pre={pre}")

    # 3) 麦克风抢占解说
    ok, pre = arb.claim("mic")
    if not (ok and pre):
        failures.append(f"mic 应该抢占解说：ok={ok} pre={pre}")
    if not arb.preempted("commentary"):
        failures.append("解说应该知道被 mic 抢占了")

    # 4) 观众抢占麦克风（观众优先级最高）
    ok, pre = arb.claim("viewer")
    if not (ok and pre):
        failures.append(f"viewer 应该抢占 mic：ok={ok} pre={pre}")
    if arb.state()["holder"] != "viewer":
        failures.append("抢完持有者应该是 viewer")

    # 5) 观众在说时，mic 和解说都不能开口
    for kind in ("mic", "commentary"):
        ok, pre = arb.claim(kind)
        if ok or pre:
            failures.append(f"viewer 在说时 {kind} 应被拒绝：ok={ok} pre={pre}")

    # 6) 老名字 reply 等同于 mic，不会和 mic 互相抢
    reset()
    arb.claim("mic")
    ok, pre = arb.claim("reply")
    if not ok or pre:
        failures.append(f"reply 应该等同于 mic（续命），实际 ok={ok} pre={pre}")

    # 7) 释放：非持有者释放不生效
    reset()
    arb.claim("viewer")
    arb.release("commentary")
    if arb.state()["holder"] != "viewer":
        failures.append("非持有者不该清掉 viewer")
    arb.release("viewer")
    if arb.state()["holder"]:
        failures.append("持有者释放后应该是空的")

    # 8) idle 最低，抢不过任何出声的
    reset()
    arb.claim("commentary")
    if arb.claim("idle")[0]:
        failures.append("idle 不该抢过解说")

    # 9) 未知角色一律拒绝
    if arb.claim("unknown")[0]:
        failures.append("未知角色不该拿到")

    # 10) 租约到期：持有者超时没释放，别人能拿到（否则漏一次 release 就永久堵死）
    reset()
    arb.claim("viewer")
    arb._STATE["since"] = time.time() - (arb.LEASE_SECONDS + 1)
    ok, _pre = arb.claim("idle")
    if not ok:
        failures.append(f"租约到期后 idle 应该能拿到：ok={ok}")
    if arb.state()["holder"] != "idle":
        failures.append("租约到期后持有者应换成 idle")

    # 11) 租约没到期：低优先级仍然抢不到
    reset()
    arb.claim("commentary")
    arb._STATE["since"] = time.time() - (arb.LEASE_SECONDS - 10)
    if arb.claim("idle")[0]:
        failures.append("租约还没到期，idle 不该抢到")

    # 12) 主动发言统一映射：cold / recall / engage 都按 proactive 处理
    for alias in ("cold", "recall", "engage", "proactive"):
        reset()
        ok, pre = arb.claim(alias)
        if not ok or pre:
            failures.append(f"空场 {alias} 应该拿到：ok={ok} pre={pre}")
        elif arb.state()["holder"] != "proactive":
            failures.append(f"{alias} 没有映射成 proactive：{arb.state()['holder']}")

    # 13) proactive 空场能拿；mic / viewer 能抢占；proactive 抢不过它们
    reset()
    if not arb.claim("proactive")[0]:
        failures.append("proactive 空场应该能拿")
    ok, pre = arb.claim("mic")
    if not ok or not pre or not arb.preempted("proactive"):
        failures.append(f"mic 应该抢占 proactive：ok={ok} pre={pre}")
    reset()
    arb.claim("mic")
    if arb.claim("proactive")[0]:
        failures.append("proactive 不该抢过 mic")
    reset()
    arb.claim("viewer")
    if arb.claim("proactive")[0]:
        failures.append("proactive 不该抢过 viewer")

    # 14) proactive 高于 idle；idle 不能抢 proactive
    reset()
    arb.claim("idle")
    ok, pre = arb.claim("proactive")
    if not ok or not pre:
        failures.append(f"proactive 应该抢占 idle：ok={ok} pre={pre}")
    reset()
    arb.claim("proactive")
    if arb.claim("idle")[0]:
        failures.append("idle 不该抢过 proactive")

    # 14b) 解说高于主动发言：先有解说时主动项不能抢，反过来解说能抢
    reset()
    arb.claim("commentary")
    if arb.claim("proactive")[0]:
        failures.append("proactive 不该抢过 commentary")
    reset()
    arb.claim("proactive")
    ok, pre = arb.claim("commentary")
    if not ok or not pre:
        failures.append(f"commentary 应该抢占 proactive：ok={ok} pre={pre}")

    # 15) cancel 只停主动发言，不误伤 mic / viewer
    cancel = getattr(arb, "cancel", None)
    if cancel is None:
        failures.append("缺少 cancel(kind)：无法只停主动发言")
    else:
        reset()
        arb.claim("proactive")
        cancel("proactive")
        if arb.state()["holder"]:
            failures.append(f"cancel 后 proactive 应释放：{arb.state()}")
        if not arb.preempted("proactive"):
            failures.append("cancel 后播放线程应知道 proactive 被取消")
        reset()
        arb.claim("mic")
        cancel("proactive")
        if arb.state()["holder"] != "mic":
            failures.append("cancel proactive 不该清掉 mic")
        reset()
        arb.claim("viewer")
        cancel("proactive")
        if arb.state()["holder"] != "viewer":
            failures.append("cancel proactive 不该清掉 viewer")

    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 说话仲裁：观众 > 麦克风 > 解说/主动 > 空闲，抢占/续命/释放/取消都对")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
