"""说话仲裁：同一时刻只允许一个人出声，优先级和抢占规则只在这里定。

为什么需要它：语音回复（插件进程放 ffplay）和游戏解说（中台进程用 sounddevice）
是两条独立通路，各自都能出声；以前靠「解说那边查一下 TTS_ACTIVE 计数」互相避让，
但那个计数算的是**合成中**，不是**正在播**，于是经常两句话叠一起。

规则（优先级从高到低，2026-11-05 按用户要求定：观众 > 麦克风 > 解说）：
    观众互动 viewer —— 弹幕回复：最优先，谁在说都要让
    麦克风 mic —— 主播对着麦克风说话的回复
    游戏解说 commentary —— 短句，被上面两个抢占时在下一块音频停下
    主动发言 proactive —— 主动聊天/互动，让给解说和上面的回复
    空闲提示 idle —— 只出字不出声，不参与播音仲裁

用法：说话前 claim(kind)，说完 release(kind)。claim 返回 (ok, preempted)：
    ok=False 表示现在不该说话（更高优先级正占着）
    preempted=True 表示把低优先级的那个停掉（对方要自己检查被抢占后停下）

兼容：老调用方传 "reply" 一律按 mic 处理（插件改造前只分得清「在回复」）；
主动发言的 cold / recall / engage 都映射到 proactive，避免各叫各的名字互相抢。
"""
from __future__ import annotations

import time

PRIORITY = {"viewer": 4, "mic": 3, "commentary": 2, "proactive": 1.5, "idle": 1}
#: 同一档的别名，统一成规范名字再比较，避免 reply / mic 互相抢
ALIAS = {"reply": "mic", "cold": "proactive", "recall": "proactive",
         "engage": "proactive"}

_STATE = {"holder": "", "since": 0.0, "preempted": ""}

#: 租约时长：拿到出声权后要么释放、要么续期，超过这个时间视为链路崩了。
#: 不加这个，某条链路异常退出没 release，holder 会永久占着，低优先级再也说不出话。
LEASE_SECONDS = 120.0


def _expired(now: float) -> bool:
    holder = str(_STATE["holder"] or "")
    since = float(_STATE["since"] or 0.0)
    return bool(holder) and since > 0 and now - since > LEASE_SECONDS


def _canon(kind: str) -> str:
    value = str(kind or "").strip()
    return ALIAS.get(value, value)


def canonical(kind: str) -> str:
    """把 cold / recall / engage / reply 等别名换成仲裁用的规范名字。"""
    return _canon(kind)


def claim(kind: str) -> tuple[bool, bool]:
    """申请出声权。返回 (能不能说, 是否抢占了别人)。"""
    kind = _canon(kind)
    if kind not in PRIORITY:
        return False, False
    now = time.time()
    if _expired(now):
        # 上一任超时没释放（崩了或漏了 finally）：当它已经说完，空出位置再判
        _STATE.update({"holder": "", "since": 0.0})
    holder = str(_STATE["holder"] or "")
    mine = PRIORITY[kind]
    if not holder:
        _STATE.update({"holder": kind, "since": now, "preempted": ""})
        return True, False
    if holder == kind:
        _STATE["since"] = now      # 同一方续命，不重复计数
        return True, False
    theirs = PRIORITY.get(holder, 0)
    if mine > theirs:
        _STATE.update({"holder": kind, "since": now, "preempted": holder})
        return True, True          # 抢到了，告诉对方「你被顶了」
    return False, False            # 对方更重要，这句别说


def release(kind: str) -> None:
    """说完释放；只有当前持有者能释放，避免抢占后被对方误清。"""
    if str(_STATE["holder"] or "") == _canon(kind):
        _STATE.update({"holder": "", "since": 0.0})


def cancel(kind: str = "proactive") -> bool:
    """主动取消正在说的某一档；只动这一档，不误伤 mic / viewer。

    播放线程每写一块查 preempted(kind)，看到标记就停。返回是否真的取消了。
    """
    value = _canon(kind)
    if value not in PRIORITY:
        return False
    if str(_STATE["holder"] or "") != value:
        return False
    _STATE.update({"holder": "", "since": 0.0, "preempted": value})
    return True


def preempted(kind: str) -> bool:
    """我是不是被更高优先级抢掉了（解说循环里每写一块都查一下）。"""
    return str(_STATE.get("preempted") or "") == _canon(kind)


def state() -> dict:
    """当前谁在说、说了多久。"""
    holder = str(_STATE["holder"] or "")
    return {
        "holder": holder,
        "since": float(_STATE["since"] or 0.0),
        "age": (time.time() - float(_STATE["since"] or 0.0)) if holder else 0.0,
        "speaking": bool(holder),
    }
