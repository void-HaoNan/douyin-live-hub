"""主动发言闭环：source 映射、真实播放结果、调度计数、取消、TTL 与主动互动。

全部用假 HTTP、假进程、假气泡和假队列，不起 ffplay、不出声、不写真实气泡、
不调模型。只有 completed 才算说过；text-only 只算 shown。
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import threading
import time
import types
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import commentary_voice as cv
import speech_arbiter as arb
import viewer_engage as ve
from lib import reply_performance, settings, speech_bus, speech_gate

# ---------- 假对象 ----------

class FakeBubble:
    def __init__(self):
        self.shows = []
        self.policy = types.SimpleNamespace(BUBBLE_COMMENTARY=2)

    def speech_ttl(self, text):
        return 3000

    def show(self, text, prio=None, ttl=None, source=""):
        self.shows.append({"text": text, "prio": prio, "ttl": ttl, "source": source})
        return True


class FakeQueue:
    def __init__(self):
        self.holds = []
        self.releases = []
        self.pids = []

    def duck_hold(self, name="voice"):
        self.holds.append(name)

    def duck_release(self, name="voice", delay=2.2):
        self.releases.append(name)

    def register_voice_pid(self, pid, on=True):
        self.pids.append((pid, bool(on)))

    def voice_gain(self):
        return 1.0


class FakeResponse:
    def __init__(self, chunks, status=200, on_read=None):
        self.chunks = list(chunks)
        self.status = status
        self.on_read = on_read
        self.calls = 0
        self.closed = False

    def read(self, size):
        index = self.calls
        self.calls += 1
        if self.on_read is not None:
            self.on_read(index)
        if not self.chunks:
            return b""
        return self.chunks.pop(0)

    def close(self):
        self.closed = True


class FakeStdin:
    def __init__(self, proc):
        self.proc = proc

    def write(self, data):
        self.proc.writes.append(data)
        if self.proc.on_write is not None:
            self.proc.on_write(len(self.proc.writes))

    def close(self):
        self.proc.stdin_closed = True


class FakeProc:
    def __init__(self, returncode=0, on_write=None, wait_error=None):
        self.returncode = returncode
        self.on_write = on_write
        self.wait_error = wait_error
        self.writes = []
        self.stdin = FakeStdin(self)
        self.stdin_closed = False
        self.pid = 4321
        self.waited = False
        self.killed = False
        self._exited = False

    def wait(self, timeout=None):
        self.waited = True
        if self.wait_error is not None:
            raise self.wait_error
        self._exited = True
        return self.returncode

    def poll(self):
        return self.returncode if self._exited else None

    def kill(self):
        self.killed = True
        self._exited = True
        self.returncode = -9


def reset_arb():
    arb._STATE.update({"holder": "", "since": 0.0, "preempted": ""})


def reset_bus():
    speech_bus._STOP.clear()
    with speech_bus._LOCK:
        speech_bus._PENDING[:] = []
        speech_bus._HISTORY[:] = []
    speech_bus._STATE.update({
        "last_text": "", "last_at": 0.0, "spoken": 0, "shown": 0, "dropped": 0,
        "running": False, "last_result": "", "last_error": "",
        "results": {"completed": 0, "failed": 0, "preempted": 0, "unavailable": 0},
    })
    speech_bus._GEN = 0


def bus_item(text="主动一句", source="cold", speak=True, on_result=None):
    return {"text": text, "source": source, "prio": 1, "speak": speak,
            "ttl": None, "at": time.time(), "on_result": on_result}


def run_speak(*, chunks, status=200, text="主动一句", kind="proactive",
              popen_error=None, proc=None, url_error=None, response_on_read=None,
              bubble=None, queue=None, on_setup=None):
    reset_arb()
    cv._BUSY["on"] = False
    fake_bubble = bubble or FakeBubble()
    fake_queue = queue or FakeQueue()
    fake_proc = proc or FakeProc()
    calls = {"urlopen": 0, "popen": 0}

    def urlopen(request, timeout=30):
        calls["urlopen"] += 1
        if url_error is not None:
            raise url_error
        return FakeResponse(chunks, status=status, on_read=response_on_read)

    def popen_factory(*args, **kwargs):
        calls["popen"] += 1
        if popen_error is not None:
            raise popen_error
        return fake_proc

    from lib import voice_player

    if on_setup is not None:
        on_setup()
    with mock.patch.object(cv, "bubble", fake_bubble), \
            mock.patch.object(cv, "_gain", lambda: 1.0), \
            mock.patch.object(voice_player, "voice_ffplay", lambda: "ffplay"), \
            mock.patch("subprocess.Popen", side_effect=popen_factory), \
            mock.patch("urllib.request.urlopen", side_effect=urlopen), \
            mock.patch.dict(sys.modules, {"queue_svc": fake_queue}):
        result = cv.speak(text, lambda *_: None, kind=kind)
    return result, fake_bubble, fake_queue, fake_proc, calls


# ---------- commentary_voice：四态分类 ----------

def case_claim_rejected(failures):
    def hold_mic():
        if not arb.claim("mic")[0]:
            raise AssertionError("测试准备失败：拿不到 mic")
    result, bubble, queue, _proc, calls = run_speak(chunks=[b"a"], on_setup=hold_mic)
    if result != "unavailable":
        failures.append(f"claim 被拒应 unavailable，实际 {result!r}")
    if calls["urlopen"] or bubble.shows or queue.holds:
        failures.append("claim 被拒后不该合成、写气泡或压音")
    if arb.state()["holder"] != "mic":
        failures.append("claim 被拒不该清掉 mic")
    arb.release("mic")


def case_http_status_failure(failures):
    result, bubble, queue, _proc, calls = run_speak(chunks=[b"a"], status=500)
    if result != "failed":
        failures.append(f"合成 HTTP 失败应 failed，实际 {result!r}")
    if calls["popen"]:
        failures.append("合成失败不该起播放器")
    if bubble.shows or queue.holds:
        failures.append("合成失败不该写气泡或压音")
    if arb.state()["holder"]:
        failures.append("合成失败后租约没释放")


def case_http_exception(failures):
    result, bubble, queue, _proc, _calls = run_speak(chunks=[], url_error=OSError("down"))
    if result != "failed":
        failures.append(f"合成连接异常应 failed，实际 {result!r}")
    if bubble.shows or queue.holds or arb.state()["holder"]:
        failures.append("合成连接异常后气泡/压音/租约未清")


def case_popen_failure(failures):
    result, bubble, queue, _proc, calls = run_speak(
        chunks=[b"a"], popen_error=OSError("no player"))
    if result != "failed":
        failures.append(f"Popen 失败应 failed，实际 {result!r}")
    if calls["popen"] != 1:
        failures.append("Popen 没有被调用")
    if bubble.shows or queue.holds:
        failures.append("Popen 失败前不该写气泡或压音")
    if arb.state()["holder"]:
        failures.append("Popen 失败后租约没释放")


def case_empty_audio(failures):
    result, bubble, queue, proc, _calls = run_speak(chunks=[])
    if result != "failed":
        failures.append(f"空音频应 failed，实际 {result!r}")
    if bubble.shows or queue.holds:
        failures.append("空音频不该写气泡或压音")
    if arb.state()["holder"]:
        failures.append("空音频后租约没释放")
    if not proc.stdin_closed:
        failures.append("空音频后播放器 stdin 没关闭")


def case_broken_pipe(failures):
    def broken(_count):
        raise BrokenPipeError("play pipe closed")
    proc = FakeProc(on_write=broken)
    result, bubble, queue, proc, _calls = run_speak(chunks=[b"a", b"b"], proc=proc)
    if result != "failed":
        failures.append(f"BrokenPipe 应 failed，实际 {result!r}")
    if len(bubble.shows) != 1 or queue.holds != ["commentary"]:
        failures.append("首块音频后应已写气泡并压音（BrokenPipe 属播放失败）")
    if not proc.killed:
        failures.append("BrokenPipe 后播放进程没回收")
    if arb.state()["holder"]:
        failures.append("BrokenPipe 后租约没释放")
    if not queue.pids or queue.pids[-1] != (proc.pid, False):
        failures.append(f"BrokenPipe 后语音 PID 没注销：{queue.pids}")


def case_nonzero_exit(failures):
    proc = FakeProc(returncode=7)
    result, bubble, queue, proc, _calls = run_speak(chunks=[b"a"], proc=proc)
    if result != "failed":
        failures.append(f"播放器非零退出应 failed，实际 {result!r}")
    if len(bubble.shows) != 1 or queue.holds != ["commentary"]:
        failures.append("首块音频后应写气泡并压音")
    if not proc.waited:
        failures.append("播放器退出码没有被等待")
    if arb.state()["holder"]:
        failures.append("非零退出后租约没释放")


def case_completed(failures):
    bubble = FakeBubble()
    queue = FakeQueue()
    seen = {}

    def on_read(index):
        if index == 0:
            seen["bubble_before"] = list(bubble.shows)
            seen["duck_before"] = list(queue.holds)

    proc = FakeProc(returncode=0)
    result, bubble, queue, proc, _calls = run_speak(
        chunks=[b"a", b"b"], bubble=bubble, queue=queue, proc=proc,
        response_on_read=on_read)
    if result != "completed":
        failures.append(f"首块 + 正常结束应 completed，实际 {result!r}")
    if seen.get("bubble_before") or seen.get("duck_before"):
        failures.append("首块音频前就写了气泡或压音")
    if len(bubble.shows) != 1 or queue.holds != ["commentary"]:
        failures.append(f"完成后气泡/压音次数不对：{bubble.shows} {queue.holds}")
    if len(proc.writes) != 2 or not proc.stdin_closed:
        failures.append(f"PCM 写入不完整：{len(proc.writes)} 块，closed={proc.stdin_closed}")
    if queue.pids[:1] != [(proc.pid, True)] or queue.pids[-1:] != [(proc.pid, False)]:
        failures.append(f"语音 PID 登记/注销不对：{queue.pids}")
    if queue.releases != ["commentary"]:
        failures.append(f"压音没有释放：{queue.releases}")
    if arb.state()["holder"]:
        failures.append("completed 后租约没释放")


def case_preempt_mid_play(failures):
    def take_over(_count):
        ok, pre = arb.claim("mic")
        if not ok or not pre:
            raise AssertionError("测试准备失败：mic 没抢到")
    proc = FakeProc(on_write=take_over)
    result, bubble, _queue, _proc, _calls = run_speak(
        chunks=[b"a", b"b"], proc=proc)
    if result != "preempted":
        failures.append(f"播放中被抢占应 preempted，实际 {result!r}")
    if len(bubble.shows) != 1:
        failures.append("首块音频后允许已写气泡，但应只写一次")
    if arb.state()["holder"] != "mic":
        failures.append("被抢占后 release proactive 不该清掉 mic")
    arb.release("mic")


def case_preempt_before_first_audio(failures):
    def take_over(_index):
        arb.claim("mic")

    result, bubble, queue, _proc, _calls = run_speak(
        chunks=[b"a", b"b"], response_on_read=take_over)
    if result != "preempted":
        failures.append(f"首块前被抢占应 preempted，实际 {result!r}")
    if bubble.shows or queue.holds:
        failures.append("首块音频前被抢占不该写气泡或压音")
    if arb.state()["holder"] != "mic":
        failures.append("首块前被抢占后 mic 应仍然是持有者")
    arb.release("mic")


def case_empty_text(failures):
    result, bubble, queue, _proc, calls = run_speak(chunks=[b"a"], text="  ")
    if result != "unavailable":
        failures.append(f"空文本应 unavailable，实际 {result!r}")
    if calls["urlopen"] or bubble.shows or queue.holds or arb.state()["holder"]:
        failures.append("空文本不该合成、写气泡、压音或占租约")


def case_async_callback(failures):
    for expected in ("completed", "failed"):
        reset_arb()
        cv._BUSY["on"] = False
        got = []
        done = threading.Event()

        def fake_play(text, printer, kind="commentary", _result=expected):
            return _result

        def on_result(result, _got=got, _done=done):
            _got.append(result)
            _done.set()

        with mock.patch.object(cv, "_play_pcm", side_effect=fake_play):
            cv.speak_async("异步一句", lambda *_: None, kind="proactive",
                           on_result=on_result)
            if not done.wait(2):
                failures.append(f"speak_async 没回调 {expected}")
                continue
        if got != [expected]:
            failures.append(f"speak_async 回调结果不对：{got}，应为 {expected}")
        if cv._BUSY["on"]:
            failures.append("speak_async 结束后 _BUSY 没复位")
        if arb.state()["holder"]:
            failures.append("speak_async 结束后租约没释放")


def case_async_callback_exception(failures):
    reset_arb()
    cv._BUSY["on"] = False
    got = []
    done = threading.Event()

    def boom(*_args, **_kwargs):
        raise RuntimeError("play exploded")

    with mock.patch.object(cv, "_play_pcm", side_effect=boom):
        cv.speak_async("异步异常", lambda *_: None, kind="proactive",
                       on_result=lambda result: (got.append(result), done.set()))
        if not done.wait(2):
            failures.append("speak_async 异常时没有回调")
            return
    if got != ["failed"]:
        failures.append(f"speak_async 异常应回调 failed，实际 {got}")
    if cv._BUSY["on"]:
        failures.append("speak_async 异常后 _BUSY 没复位")


# ---------- speech_bus：完成才算、四态分开、取消与 TTL ----------

def case_bus_only_completed_counts(failures):
    reset_bus()
    seen = []
    mark = mock.Mock()
    with mock.patch.object(cv, "speak", return_value="completed"), \
            mock.patch.object(speech_gate, "mark", mark):
        speech_bus._say(bus_item(on_result=seen.append))
    state = speech_bus.state()
    if state.get("spoken") != 1:
        failures.append(f"completed 应 spoken+1，实际 {state.get('spoken')}")
    if state.get("results", {}).get("completed") != 1:
        failures.append(f"completed 结果计数不对：{state.get('results')}")
    if mark.call_count != 1:
        failures.append("completed 应调用 speech_gate.mark")
    if not speech_bus._HISTORY:
        failures.append("completed 应写历史")
    if seen != ["completed"]:
        failures.append(f"on_result 没收到 completed：{seen}")


def case_bus_failure_states(failures):
    for result in ("failed", "preempted", "unavailable"):
        reset_bus()
        mark = mock.Mock()
        with mock.patch.object(cv, "speak", return_value=result), \
                mock.patch.object(speech_gate, "mark", mark):
            speech_bus._say(bus_item())
        state = speech_bus.state()
        if state.get("spoken"):
            failures.append(f"{result} 不该 spoken+1：{state.get('spoken')}")
        if mark.call_count:
            failures.append(f"{result} 不该 speech_gate.mark")
        if speech_bus._HISTORY:
            failures.append(f"{result} 不该写历史")
        if state.get("results", {}).get(result) != 1:
            failures.append(f"{result} 计数不对：{state.get('results')}")
        if state.get("last_result") != result:
            failures.append(f"last_result 不是 {result}：{state.get('last_result')}")


def case_bus_text_only_counts_shown(failures):
    reset_bus()
    show = mock.Mock(return_value=True)
    mark = mock.Mock()
    with mock.patch("bubble.show", show), mock.patch.object(speech_gate, "mark", mark):
        speech_bus._say(bus_item(source="idle", speak=False))
    state = speech_bus.state()
    if show.call_count != 1:
        failures.append("text-only 应写一次气泡")
    if state.get("shown") != 1:
        failures.append(f"text-only 应 shown+1，实际 {state.get('shown')}")
    if state.get("spoken"):
        failures.append("text-only 不该 spoken+1")
    if mark.call_count or speech_bus._HISTORY:
        failures.append("text-only 不该 mark 或写说话历史")
    if state.get("results", {}).get("completed"):
        failures.append("text-only 不该算音频 completed")


def case_bus_disabled_request(failures):
    reset_bus()
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=False):
        accepted = speech_bus.request("不该排队", "cold")
    if accepted:
        failures.append("主动发言关闭时 request 不应接受")
    if speech_bus.state().get("pending_count"):
        failures.append("主动发言关闭时不应留下待处理")


def case_bus_enabled_recheck(failures):
    reset_bus()
    off = mock.patch.object(settings, "get",
                            side_effect=lambda key, default=None:
                            False if key == "chat.recall" else default)
    with off, mock.patch.object(reply_performance, "effective",
                                return_value={"active_gap": 45}):
        if speech_bus._proactive_enabled():
            failures.append("chat.recall=false 时主动发言应关闭")
    with mock.patch.object(settings, "get",
                           side_effect=lambda key, default=None: default), \
            mock.patch.object(reply_performance, "effective",
                              return_value={"active_gap": 0}):
        if speech_bus._proactive_enabled():
            failures.append("active_gap=0 时主动发言应关闭")
    with mock.patch.object(settings, "get",
                           side_effect=lambda key, default=None: default), \
            mock.patch.object(reply_performance, "effective",
                              return_value={"active_gap": 45}):
        if not speech_bus._proactive_enabled():
            failures.append("开关打开且间隔>0 时主动发言应可用")


def case_bus_pending_ttl(failures):
    reset_bus()
    old = bus_item()
    old["at"] = time.time() - speech_bus.PENDING_TTL - 1
    speech_bus._PENDING.append(old)
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True), \
            mock.patch.object(speech_gate, "allow", return_value=True), \
            mock.patch.object(cv, "speak") as speak:
        handled = speech_bus._tick_once()
    if not handled:
        failures.append("过期待处理应被消费掉")
    if speech_bus.state().get("pending_count"):
        failures.append("过期待处理没清掉")
    if speak.called:
        failures.append("过期待处理不该再播")
    if speech_bus.state().get("results", {}).get("unavailable") != 1:
        failures.append("过期待处理应记 unavailable")


def case_bus_no_requeue_when_busy(failures):
    reset_bus()
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True):
        speech_bus.request("让路", "cold", on_result=lambda _result: None)
    reset_arb()
    arb.claim("mic")
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True), \
            mock.patch.object(speech_gate, "allow", return_value=True), \
            mock.patch.object(cv, "speak") as speak:
        speech_bus._tick_once()
    if speech_bus.state().get("pending_count"):
        failures.append("mic 占用时主动项不应反复回队")
    if speak.called:
        failures.append("mic 占用时主动项不该播放")
    if speech_bus.state().get("results", {}).get("unavailable") != 1:
        failures.append("mic 占用导致让路应记 unavailable")
    arb.release("mic")


def case_bus_no_requeue_when_gate_closed(failures):
    reset_bus()
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True):
        speech_bus.request("冷却中", "cold")
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True), \
            mock.patch.object(speech_gate, "allow", return_value=False), \
            mock.patch.object(cv, "speak") as speak:
        speech_bus._tick_once()
    if speech_bus.state().get("pending_count"):
        failures.append("闸门未放行时主动项不应反复回队")
    if speak.called:
        failures.append("闸门未放行时主动项不该播放")


def case_bus_cancel(failures):
    reset_bus()
    seen = []
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True):
        speech_bus.request("取消我", "cold", on_result=seen.append)
    removed = speech_bus.cancel()
    if removed != 1:
        failures.append(f"cancel 应清 1 条待处理，实际 {removed}")
    if speech_bus.state().get("pending_count"):
        failures.append("cancel 后仍有待处理")
    if seen != ["unavailable"]:
        failures.append(f"cancel 应回调 unavailable，实际 {seen}")


def case_bus_cancel_keeps_mic(failures):
    reset_arb()
    arb.claim("mic")
    speech_bus.cancel()
    if arb.state()["holder"] != "mic":
        failures.append("cancel 主动发言不该误伤 mic")
    arb.release("mic")


def case_bus_cancel_active_playback(failures):
    reset_arb()
    arb.claim("proactive")
    speech_bus.cancel()
    if arb.state()["holder"]:
        failures.append("cancel 应停止当前主动播放的租约")
    if not arb.preempted("proactive"):
        failures.append("cancel 后播放线程应知道主动发言被取消")


def case_bus_stop_restart(failures):
    reset_bus()
    with mock.patch.object(speech_bus, "_proactive_enabled", return_value=True):
        speech_bus.request("停止前", "cold")
    speech_bus.stop()
    if speech_bus.state().get("pending_count"):
        failures.append("stop 应清空待处理")
    speech_bus.start(lambda *_: None)
    try:
        if speech_bus.state().get("pending_count"):
            failures.append("重开后补播了旧待处理")
        if speech_bus.state().get("spoken"):
            failures.append("重开后不应补记旧发言")
    finally:
        speech_bus.stop()


# ---------- viewer_engage：主动互动让路、完成才计数 ----------

def patch_engagement(viewer, text):
    now = time.time()
    return [
        mock.patch.object(ve.game_mode, "active", return_value=True),
        mock.patch.object(ve, "recent_viewers",
                          return_value=[{"name": viewer, "text": "晚上好", "ts": now}]),
        mock.patch.object(ve, "compose", return_value=text),
        mock.patch.object(ve.stardew_bridge, "read", return_value={}),
    ]


def case_viewer_disabled(failures):
    for recall, gap in ((False, 45), (True, 0)):
        reset_bus()
        ve._STATE.update({"last_at": 0.0, "last_name": "", "count": 0,
                          "last_text": "", "last_error": ""})
        patches = patch_engagement("小猫", "搭一句")
        with patches[0], patches[1], patches[2], patches[3], \
                mock.patch.object(settings, "get",
                                  side_effect=lambda key, default=None,
                                  _recall=recall: _recall if key == "chat.recall" else default), \
                mock.patch.object(reply_performance, "enabled", None), \
                mock.patch.object(reply_performance, "effective",
                                  return_value={"active_gap": gap}):
            ok, _why = ve.should_engage()
        if ok:
            failures.append(f"recall={recall} gap={gap} 时不应主动互动")


def case_viewer_reply_enabled_gate(failures):
    patches = patch_engagement("小猫", "搭一句")
    with patches[0], patches[1], patches[2], patches[3], \
            mock.patch.object(settings, "get",
                              side_effect=lambda key, default=None: default), \
            mock.patch.object(reply_performance, "enabled", return_value=False), \
            mock.patch.object(reply_performance, "effective",
                              return_value={"active_gap": 45}):
        ok, _why = ve.should_engage()
    if ok:
        failures.append("reply_performance.enabled=false 时不应主动互动")


def case_viewer_completed_count(failures):
    for result in ("completed", "failed", "preempted", "unavailable"):
        reset_bus()
        ve._STATE.update({"last_at": 0.0, "last_name": "", "count": 0,
                          "last_text": "", "last_error": ""})
        calls = []

        def fake_speak_async(text, printer=print, kind="commentary", on_result=None,
                             _result=result, _calls=calls):
            _calls.append({"text": text, "kind": kind})
            if on_result is not None:
                on_result(_result)

        patches = patch_engagement("小猫", "搭一句")
        with patches[0], patches[1], patches[2], patches[3], \
                mock.patch.object(ve, "_proactive_enabled", return_value=True), \
                mock.patch.object(cv, "speak_async", fake_speak_async):
            text = ve.tick(lambda *_: None, speaking=False)
        if text != "搭一句":
            failures.append(f"{result} 时 tick 应返回生成文本，实际 {text!r}")
        if not calls or calls[0]["kind"] != "proactive":
            failures.append(f"主动互动不该用观众最高档：{calls}")
        expected = 1 if result == "completed" else 0
        if ve.state().get("count") != expected:
            failures.append(f"{result} 时计数应为 {expected}，实际 {ve.state().get('count')}")


# ---------- /live/off：取消主动发言，保持旧字段 ----------

def response_body(response):
    raw = response.text
    if callable(raw):
        raw = asyncio.run(raw())
    return json.loads(raw)


def case_live_off_cancels(failures):
    import ambient
    import hub_handlers_usage as usage
    import mic_listen
    import queue_svc
    import screen_vision

    calls = []

    class FakeRequest:
        pass

    with mock.patch.object(queue_svc, "stop_playback", return_value="stopped"), \
            mock.patch.object(ambient, "pause", return_value={"ok": True}), \
            mock.patch.object(mic_listen, "stop"), \
            mock.patch.object(screen_vision, "stop"), \
            mock.patch.object(speech_bus, "cancel",
                              side_effect=lambda source=None: calls.append(source) or 0), \
            mock.patch.object(arb, "release"):
        response = asyncio.run(usage.handle_live_off(FakeRequest()))
    body = response_body(response)
    if calls != [None]:
        failures.append(f"/live/off 应无参取消主动发言，实际 {calls}")
    if body.get("speech") != "已释放":
        failures.append(f"/live/off 的 speech 字段变了：{body.get('speech')}")
    if "proactive" not in body:
        failures.append(f"/live/off 没报告主动发言取消结果：{body}")


# ---------- 汇总 ----------

def main() -> int:
    failures = []
    cases = [
        ("claim 被拒", case_claim_rejected),
        ("合成 HTTP 失败", case_http_status_failure),
        ("合成连接异常", case_http_exception),
        ("Popen 失败", case_popen_failure),
        ("空音频", case_empty_audio),
        ("BrokenPipe", case_broken_pipe),
        ("非零退出", case_nonzero_exit),
        ("正常完成", case_completed),
        ("播放中被抢占", case_preempt_mid_play),
        ("首块前被抢占", case_preempt_before_first_audio),
        ("空文本", case_empty_text),
        ("speak_async 回调", case_async_callback),
        ("speak_async 异常回调", case_async_callback_exception),
        ("只有 completed 计数", case_bus_only_completed_counts),
        ("失败四态分开", case_bus_failure_states),
        ("text-only 记 shown", case_bus_text_only_counts_shown),
        ("关闭时不排队", case_bus_disabled_request),
        ("enabled 复检", case_bus_enabled_recheck),
        ("待处理 TTL", case_bus_pending_ttl),
        ("mic 占用不反复回队", case_bus_no_requeue_when_busy),
        ("闸门关闭不反复回队", case_bus_no_requeue_when_gate_closed),
        ("cancel 清待处理", case_bus_cancel),
        ("cancel 不误伤 mic", case_bus_cancel_keeps_mic),
        ("cancel 停止当前主动播放", case_bus_cancel_active_playback),
        ("停止重开不补播", case_bus_stop_restart),
        ("主动互动关闭检查", case_viewer_disabled),
        ("主动互动 reply_performance.enabled 门控", case_viewer_reply_enabled_gate),
        ("主动互动完成计数", case_viewer_completed_count),
        ("/live/off 取消", case_live_off_cancels),
    ]
    for name, case in cases:
        try:
            case(failures)
        except Exception as error:  # noqa: BLE001 - 单个用例异常也要继续跑
            failures.append(f"{name} 异常：{type(error).__name__}: {error}")
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 主动发言闭环：四态分类、完成计数、取消、TTL、主动互动让路都正确")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
