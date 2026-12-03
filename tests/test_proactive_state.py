"""M6 主动状态契约：统一间隔、用户静默、模型退避、真实播放结果。

全部使用临时设置、临时聊天日志、假模型和假 speech_bus；不读真实配置、密钥或日志。
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import tempfile
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import fun_recall
import idle_bubble
import lib
from lib import policy, reply_performance, settings, speech_gate, speech_pace

FAILURES: list[str] = []


def check(ok, message):
    if not ok:
        FAILURES.append(message)


def write_chat(path: str, rows=(), raw=()) -> None:
    with open(path, "w", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)
        handle.writelines(line + "\n" for line in raw)


def append_chat(path: str, rows=()) -> None:
    with open(path, "a", encoding="utf-8") as handle:
        handle.writelines(json.dumps(row, ensure_ascii=False) + "\n" for row in rows)


ALIASES = {"recall": "chat.recall", "frequency": "chat.frequency",
           "min_gap": "chat.min_gap", "auto_frequency": "chat.auto_frequency",
           "context_profile": "voice.context_profile",
           "chat_provider": "llm.chat_provider"}


def configure(**values) -> None:
    settings.update_many({ALIASES.get(key, key): value for key, value in values.items()})


def reset_recall() -> None:
    fun_recall._STOP.clear()
    fun_recall._THREAD = None
    fun_recall._STATE.update({
        "last_say_at": 0.0, "last_text": "", "streak": 0,
        "attempt_at": 0.0, "model_failures": 0, "model_next_at": 0.0,
    })


def reset_idle() -> None:
    idle_bubble._STOP.clear()
    idle_bubble._THREAD = None
    idle_bubble._STATE.update({
        "started_at": 0.0, "last_post": 0.0, "last_text": "", "last_topic": "",
        "model_failures": 0, "model_next_at": 0.0,
    })


class FakeBus:
    def __init__(self, status: str = "", accepted: bool = True):
        self.calls: list[dict] = []
        self.status = status
        self.accepted = accepted

    def request(self, text, source, prio=policy.BUBBLE_WELCOME, speak=True,
                ttl=None, on_result=None):
        self.calls.append({"text": text, "source": source, "prio": prio,
                           "speak": speak, "ttl": ttl, "on_result": on_result})
        if self.status and on_result:
            on_result(self.status)
        return self.accepted


@contextlib.contextmanager
def fake_bus(status: str = "", accepted: bool = True):
    bus = FakeBus(status, accepted)
    real_module = sys.modules.get("lib.speech_bus")
    real_attr = getattr(lib, "speech_bus", None)
    sys.modules["lib.speech_bus"] = bus
    lib.speech_bus = bus
    try:
        yield bus
    finally:
        if real_module is None:
            sys.modules.pop("lib.speech_bus", None)
        else:
            sys.modules["lib.speech_bus"] = real_module
        if real_attr is None:
            try:
                del lib.speech_bus
            except AttributeError:
                pass
        else:
            lib.speech_bus = real_attr


def test_reply_performance_switch() -> None:
    configure(frequency="quiet", min_gap=45, recall=True)
    state = reply_performance.effective()
    check(state["active_gap"] == 135, f"安静档最终间隔应为 135，实际 {state['active_gap']}")
    check(reply_performance.enabled() is True, "chat.recall 打开且间隔 >0 时应允许主动发言")
    text = reply_performance.describe()
    for token in ("主动发言开", "间隔 135 秒", "回复最多 1 句", "精简上下文"):
        check(token in text, f"describe 缺少「{token}」：{text}")

    configure(recall=False)
    check(reply_performance.enabled() is False, "chat.recall 关闭时仍允许主动发言")
    text = reply_performance.describe()
    check("主动发言关" in text, f"describe 没有显示真实开关：{text}")
    check("间隔 135 秒" in text, f"关闭时 describe 仍应显示最终 active_gap：{text}")

    configure(recall=True, min_gap=0, frequency="normal")
    check(reply_performance.enabled() is False, "间隔 0 时仍允许主动发言")
    text = reply_performance.describe()
    check("主动发言关" in text and "间隔 0 秒" in text,
          f"间隔 0 时 describe 不对：{text}")

    values = {"chat.recall": True, "chat.min_gap": 45, "chat.auto_frequency": False,
              "chat.frequency": "normal"}
    check(reply_performance.enabled(values) is True, "enabled(values) 没按传入值判断")
    check(reply_performance.enabled(values | {"chat.recall": False}) is False,
          "enabled(values) 没看 chat.recall")
    check(reply_performance.enabled(values | {"chat.min_gap": 0}) is False,
          "enabled(values) 没看 active_gap")


def test_speech_gate_uses_final_gap() -> None:
    configure(frequency="quiet", min_gap=45, recall=True)
    check(speech_gate._gap() == 135,
          f"speech_gate 没有只消费最终 active_gap：{speech_gate._gap()}")
    speech_gate._STATE.update({"last_at": 0.0, "last_source": ""})
    check(not speech_gate.allow("test", now=134), "未到 135 秒就允许主动发言")
    check(speech_gate.allow("test", now=135), "到达最终间隔仍不允许主动发言")
    speech_gate.mark("test", now=200)
    check(not speech_gate.allow("test", now=334), "mark 后未到间隔就允许")
    check(speech_gate.allow("test", now=335), "mark 后到间隔仍不允许")

    configure(frequency="normal", min_gap=45, recall=True)
    check(speech_gate._gap() == 45, "正常档间隔被重复乘了倍数")
    configure(min_gap=0)
    check(speech_gate._gap() == 0, "0 间隔没有传到 speech_gate")
    check(not speech_gate.allow("test", now=999999), "0 间隔时仍允许主动发言")


def test_activity_rate(tmp: str) -> None:
    events = os.path.join(tmp, "events.jsonl")
    lines = [
        '{"ts":940,"type":"chat"}',
        '{"ts":939,"type":"chat"}',
        '{"ts":980,"type":"chat"}',
        '{"ts":995,"type":"chat"}',
        '{"ts":999,"type":"gift"}',
        '{"ts":1001,"type":"chat"}',
        '{"ts":998}',
        "不是 json",
        '{"ts":"坏时间","type":"chat"}',
    ]
    with open(events, "w", encoding="utf-8") as handle:
        handle.write("\ufeff" + lines[0] + "\n")
        handle.writelines(line + "\n" for line in lines[1:])
    with mock.patch.object(speech_pace, "EVENTS", events):
        check(speech_pace.activity_rate(60, now=1000) == 3.0,
              f"60 秒窗口只应数 3 条 chat：{speech_pace.activity_rate(60, now=1000)}")
        check(speech_pace.activity_rate(30, now=1000) == 4.0,
              f"30 秒窗口只应数 2 条 chat：{speech_pace.activity_rate(30, now=1000)}")
        check(speech_pace.activity_rate(120, now=1000) == 2.0,
              f"120 秒窗口速率应为 2 条/分：{speech_pace.activity_rate(120, now=1000)}")
        check(speech_pace.activity_rate(0, now=1000) == 0.0,
              "0 秒窗口应返回 0")


def test_interval_and_user_activity(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    reset_recall()
    write_chat(log, [
        {"ts": 1000, "role": "主播", "text": "我说话了"},
        {"ts": 1500, "role": "大肥鱼", "text": "AI 说话"},
        {"ts": 1600, "role": "系统", "text": "系统通知"},
    ])
    fun_recall.CHAT_LOG = log
    recall_calls: list[list] = []
    cold_calls: list[list] = []

    def recall(rows, **_kwargs):
        recall_calls.append(rows)
        return f"r{len(recall_calls)}"

    def cold(rows, **_kwargs):
        cold_calls.append(rows)
        return f"c{len(cold_calls)}"

    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall", side_effect=recall), \
            mock.patch.object(fun_recall, "compose_cold", side_effect=cold):
        check(fun_recall._tick(1020) == "", "静默不足 45 秒就生成了主动内容")
        check(bus.calls == [], "静默不足时已经排队")
        check(fun_recall._tick(1045) == "r1", "首次到 45 秒没有生成")
        check(bus.calls and bus.calls[-1]["source"] == "recall",
              f"首次主动内容来源不对：{bus.calls}")
        check(fun_recall._STATE["last_say_at"] == 0.0,
              "播放还没 completed 就更新了 last_say")
        bus.calls[-1]["on_result"]("completed")
        check(fun_recall._STATE["last_say_at"] == 1045,
              f"completed 后 last_say 应为 1045：{fun_recall._STATE}")
        check(fun_recall._STATE["last_text"] == "r1" and fun_recall._STATE["streak"] == 1,
              f"completed 后文本/节奏没更新：{fun_recall._STATE}")

        check(fun_recall._tick(1060) == "", "连续发言没有按同一 45 秒间隔")
        check(fun_recall._tick(1090) == "r2", "连续第二次没有按同一 45 秒间隔")
        bus.calls[-1]["on_result"]("completed")
        check(fun_recall._STATE["streak"] == 2, "第二次 completed 没有累计")

        append_chat(log, [
            {"ts": 1120, "role": "大肥鱼", "text": "AI 又说"},
            {"ts": 1130, "role": "系统", "text": "系统又说"},
        ])
        check(fun_recall._tick(1135) == "r3",
              "AI/系统行重置了用户静默（或连续间隔被拉长）")
        bus.calls[-1]["on_result"]("completed")

        append_chat(log, [{"ts": 1140, "role": "观众", "text": "用户说话"}])
        check(fun_recall._tick(1160) == "", "用户刚说话 20 秒就主动接话")
        check(fun_recall._tick(1185) == "r4", "用户静默满 45 秒后没有恢复主动发言")
        bus.calls[-1]["on_result"]("completed")

        # 热改：间隔 45→10 应立即按新值计算，不用重启。
        configure(min_gap=10)
        check(fun_recall._tick(1196) == "r5", "热改间隔后没有立即生效")
        bus.calls[-1]["on_result"]("completed")

        configure(recall=False)
        before = len(bus.calls)
        check(fun_recall._tick(1400) == "", "关闭 chat.recall 后仍生成主动内容")
        check(len(bus.calls) == before, "关闭 chat.recall 后仍排队")

        configure(recall=True, min_gap=0)
        check(fun_recall._tick(1500) == "", "active_gap=0 时仍生成主动内容")
        check(len(bus.calls) == before, "active_gap=0 时仍排队")


def test_no_user_no_speak(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    reset_recall()
    write_chat(log, [
        {"ts": 1500, "role": "大肥鱼", "text": "只有 AI"},
        {"ts": 1600, "role": "系统", "text": "只有系统"},
    ])
    fun_recall.CHAT_LOG = log
    recall_calls: list = []
    cold_calls: list = []
    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall",
                              side_effect=lambda rows, **_kwargs: recall_calls.append(rows) or "r"), \
            mock.patch.object(fun_recall, "compose_cold",
                              side_effect=lambda rows, **_kwargs: cold_calls.append(rows) or "c"):
        check(fun_recall._tick(5000) == "", "没有用户记录仍生成了主动内容")
        check(not recall_calls and not cold_calls, "没有用户记录仍调用了内容生成")
        check(not bus.calls, "没有用户记录仍排队")


def test_content_fallback(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    reset_recall()
    write_chat(log, [
        {"ts": 1000, "role": "主播", "text": "用户"},
        {"ts": 1000, "role": "观众", "text": "你好"},
    ])
    fun_recall.CHAT_LOG = log
    cold_calls: list = []
    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall", return_value=""), \
            mock.patch.object(fun_recall, "compose_cold",
                              side_effect=lambda rows, **_kwargs: cold_calls.append(rows) or "短承接"):
        check(fun_recall._tick(1045) == "短承接",
              "挑梗没内容时没有兜底到短承接")
        check(bus.calls[-1]["source"] == "cold", "短承接的来源不是 cold")
        check(bus.calls[-1]["prio"] == policy.BUBBLE_WELCOME + 1,
              "短承接优先级不对")
        check(len(cold_calls) == 1, "短承接兜底调用次数不对")

    reset_recall()
    cold_calls.clear()
    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall", return_value="挑梗"), \
            mock.patch.object(fun_recall, "compose_cold",
                              side_effect=lambda rows, **_kwargs: cold_calls.append(rows) or "短承接"):
        check(fun_recall._tick(1045) == "挑梗", "挑梗有内容时没有使用")
        check(bus.calls[-1]["source"] == "recall", "挑梗来源不是 recall")
        check(not cold_calls, "挑梗成功时仍调用了短承接")

    reset_recall()
    fun_recall._STATE.update({"last_text": "挑梗", "last_say_at": 1000.0,
                              "attempt_at": 1000.0})
    cold_calls.clear()
    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall", return_value="挑梗"), \
            mock.patch.object(fun_recall, "compose_cold",
                              side_effect=lambda rows, **_kwargs: cold_calls.append(rows) or "短承接2"):
        check(fun_recall._tick(1045) == "短承接2",
              "挑梗重复上一句时没有改用短承接")
        check(bus.calls[-1]["source"] == "cold", "重复挑梗时短承接来源不是 cold")
        check(len(cold_calls) == 1, "重复挑梗时没有兜底短承接")


def test_disable_during_generation(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    reset_recall()
    write_chat(log, [{"ts": 1000, "role": "主播", "text": "用户"}])
    fun_recall.CHAT_LOG = log

    def recall(rows, **_kwargs):
        settings.update_many({"chat.recall": False})
        return "生成完才关掉"

    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall", side_effect=recall), \
            mock.patch.object(fun_recall, "compose_cold", return_value="兜底"):
        check(fun_recall._tick(1045) == "",
              "生成期间关闭 chat.recall 后仍把这句话说出去")
        check(not bus.calls, "生成期间关闭后仍排队")
    configure(recall=True)


def test_no_template_fallback() -> None:
    conn = {"base": "https://fake.example/v1", "key": "k", "model": "m"}
    rows = [{"ts": 1000, "activity": "user", "role": "主播",
             "text": "笑死我了这操作"}]

    def fail(*_args):
        raise RuntimeError("模型不通")

    reset_recall()
    with mock.patch.object(fun_recall, "_chat_conn", return_value=conn), \
            mock.patch.object(fun_recall, "_request_text", side_effect=fail), \
            mock.patch.object(fun_recall, "_game_facts", return_value=""), \
            mock.patch.object(fun_recall, "_persona_rules", return_value=""):
        check(fun_recall.compose_recall(rows, now=1000) == "",
              "挑梗模型失败后仍拿模板句冒充")
        fun_recall._STATE.update({"model_failures": 0, "model_next_at": 0.0})
        check(fun_recall.compose_cold(rows, now=1000) == "",
              "短承接模型失败后仍拿模板句冒充")


def test_model_wiring() -> None:
    conn = {"base": "https://fake.example/v1/", "key": "secret-key", "model": "fake-model"}
    parts = fun_recall._request_parts(conn, "你好")
    check(parts["url"] == "https://fake.example/v1/chat/completions",
          f"模型地址不是来自完整 base：{parts['url']}")
    check(parts["headers"]["Authorization"] == "Bearer secret-key",
          f"Authorization 没有使用完整 key：{parts['headers']}")
    body = json.loads(parts["body"].decode("utf-8"))
    check(body["model"] == "fake-model", f"请求没有使用完整 model：{body}")
    check(body["messages"][-1]["content"] == "你好", f"请求内容不对：{body}")
    check("bigmodel" not in parts["url"], "仍固定使用智谱地址")

    reset_recall()
    settings.update_many({"llm.chat_provider": "provider-x"})
    picked: list[str] = []

    def pick(provider_id):
        picked.append(provider_id)
        return conn

    with mock.patch("lib.llm_pick.chat_conn", side_effect=pick), \
            mock.patch.object(fun_recall, "_request_text", return_value="好"):
        check(fun_recall._ask("你好", now=1000) == "好", "模型成功时没有返回文本")
    check(picked == ["provider-x"],
          f"_ask 没有按 llm.chat_provider 取连接：{picked}")


def test_model_backoff() -> None:
    delays = [fun_recall.model_retry_delay(n) for n in range(6)]
    check(delays == [0, 20, 40, 80, 120, 120],
          f"模型退避序列应为 0/20/40/80/120/120：{delays}")

    reset_recall()
    conn = {"base": "https://fake.example/v1", "key": "k", "model": "m"}
    calls: list = []

    def fail(*_args):
        calls.append(1)
        raise RuntimeError("模型不通")

    with mock.patch.object(fun_recall, "_chat_conn", return_value=conn), \
            mock.patch.object(fun_recall, "_request_text", side_effect=fail):
        check(fun_recall._ask("x", now=1000) == "", "模型失败仍返回了文本")
        check(len(calls) == 1 and fun_recall._STATE["model_failures"] == 1,
              "第一次失败没有记账")
        check(fun_recall._STATE["model_next_at"] == 1020,
              f"第一次失败后应等 20 秒：{fun_recall._STATE['model_next_at']}")
        check(fun_recall._ask("x", now=1019) == "" and len(calls) == 1,
              "退避期内仍在请求模型")
        check(fun_recall._ask("x", now=1020) == "" and len(calls) == 2,
              "20 秒后没有重试")
        check(fun_recall._STATE["model_next_at"] == 1060,
              f"第二次失败后应等 40 秒：{fun_recall._STATE['model_next_at']}")
        check(fun_recall._ask("x", now=1060) == "" and len(calls) == 3,
              "40 秒后没有重试")
        check(fun_recall._STATE["model_next_at"] == 1140,
              f"第三次失败后应等 80 秒：{fun_recall._STATE['model_next_at']}")
        check(fun_recall._ask("x", now=1140) == "" and len(calls) == 4,
              "80 秒后没有重试")
        check(fun_recall._STATE["model_next_at"] == 1260,
              f"第四次失败后应封顶 120 秒：{fun_recall._STATE['model_next_at']}")
        check(fun_recall._ask("x", now=1260) == "" and len(calls) == 5,
              "120 秒后没有重试")
        check(fun_recall._STATE["model_next_at"] == 1380,
              f"第五次失败后仍应封顶 120 秒：{fun_recall._STATE['model_next_at']}")
        check(fun_recall._ask("x", now=1379) == "" and len(calls) == 5,
              "封顶退避期内仍在请求模型")
        check(fun_recall._ask("x", now=1380) == "" and len(calls) == 6,
              "封顶退避结束后没有重试")

    reset_recall()
    with mock.patch.object(fun_recall, "_chat_conn", return_value=conn), \
            mock.patch.object(fun_recall, "_request_text", return_value="成功"):
        check(fun_recall._ask("x", now=2000) == "成功", "模型成功时没有返回")
        check(fun_recall._STATE["model_failures"] == 0
              and fun_recall._STATE["model_next_at"] == 0.0,
              "模型成功后没有清零退避")


def test_tick_model_backoff(log: str) -> None:
    configure(frequency="normal", min_gap=1, recall=True)
    reset_recall()
    write_chat(log, [{"ts": 1000, "role": "主播", "text": "用户"}])
    fun_recall.CHAT_LOG = log
    conn = {"base": "https://fake.example/v1", "key": "k", "model": "m"}
    calls: list = []

    def fail(*_args):
        calls.append(1)
        raise RuntimeError("模型不通")

    rows = [{"ts": 1000, "activity": "user", "role": "主播", "text": "你好"}]
    with mock.patch.object(fun_recall, "_chat_conn", return_value=conn), \
            mock.patch.object(fun_recall, "_request_text", side_effect=fail), \
            mock.patch.object(fun_recall, "_chat", return_value=rows), \
            fake_bus() as bus:
        check(fun_recall._tick(1001) == "", "模型失败时仍生成了内容")
        check(len(calls) == 1, "到期后没有请求模型")
        check(fun_recall._tick(1002) == "" and len(calls) == 1,
              "模型失败后每秒都在请求")
        check(fun_recall._tick(1020) == "" and len(calls) == 1,
              "未到 20 秒就重试模型")
        check(fun_recall._tick(1021) == "" and len(calls) == 2,
              "20 秒后没有重试模型")
        check(fun_recall._tick(1022) == "" and len(calls) == 2,
              "第二次失败后仍在每秒请求")
        check(not bus.calls, "模型失败却排队了模板话")


def test_post_results(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    reset_recall()
    write_chat(log, [{"ts": 1000, "role": "主播", "text": "用户"}])
    fun_recall.CHAT_LOG = log
    recall_calls: list = []

    def recall(rows, **_kwargs):
        recall_calls.append(rows)
        return f"r{len(recall_calls)}"

    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall", side_effect=recall), \
            mock.patch.object(fun_recall, "compose_cold", return_value="c"):
        check(fun_recall._tick(1045) == "r1", "第一次到期没有生成")
        call = bus.calls[-1]
        check(call["speak"] is True and call["on_result"] is not None,
              f"没有通过 speech_bus.request 带 on_result：{call}")
        call["on_result"]("failed")
        check(fun_recall._STATE["last_say_at"] == 0.0
              and fun_recall._STATE["last_text"] == ""
              and fun_recall._STATE["streak"] == 0,
              f"播放失败被记成成功：{fun_recall._STATE}")
        call["on_result"]("preempted")
        call["on_result"]("unavailable")
        check(fun_recall._STATE["streak"] == 0, "被抢占/不可用被记成成功")
        check(fun_recall._tick(1046) == "" and len(bus.calls) == 1,
              "播放失败后每秒重复调用模型/排队")
        check(fun_recall._tick(1090) == "r2", "失败后没有按间隔重新尝试")
        check(len(recall_calls) == 2, "失败后模型调用次数不对")
        bus.calls[-1]["on_result"]("completed")
        check(fun_recall._STATE["last_say_at"] == 1090
              and fun_recall._STATE["last_text"] == "r2"
              and fun_recall._STATE["streak"] == 1,
              f"completed 没有更新成功状态：{fun_recall._STATE}")
        check(fun_recall._tick(1091) == "", "completed 后没到间隔又生成")

    check(fun_recall.result_status("completed") == "completed", "纯字符串结果没识别")
    check(fun_recall.result_status(("r2", "preempted")) == "preempted",
          "元组结果没识别")
    check(fun_recall.result_status(status="unavailable") == "unavailable",
          "关键字结果没识别")
    check(fun_recall.result_status("播放成功") == "", "未知结果不应当成成功")

    reset_recall()
    with fake_bus(accepted=False) as bus, \
            mock.patch.object(fun_recall, "compose_recall", return_value="r1"):
        check(fun_recall._tick(1045) == "", "排队被拒却报告已生成")
        check(fun_recall._STATE["last_say_at"] == 0.0, "排队被拒却记成说过")
        check(fun_recall._tick(1046) == "" and len(bus.calls) == 1,
              "排队被拒后每秒重试")
        bus.accepted = True
        check(fun_recall._tick(1090) == "r1", "排队被拒后没有按间隔重试")
        check(len(bus.calls) == 2, "排队被拒后的重试次数不对")


def test_start_stop() -> None:
    reset_recall()
    with mock.patch.object(fun_recall, "_tick", return_value=""):
        fun_recall.start(lambda _msg: None)
        thread = fun_recall._THREAD
        check(thread is not None and thread.is_alive(), "start 没有真正启动线程")
        check(fun_recall._STATE["last_say_at"] > 0, "start 没有建立启动基线")
        fun_recall.stop()
        check(fun_recall._THREAD is None, "stop 没有清掉线程句柄")
        check(thread is not None and not thread.is_alive(), "stop 没有真正停掉线程")
        fun_recall.start(lambda _msg: None)
        check(fun_recall._THREAD is not None and fun_recall._THREAD.is_alive(),
              "stop 后不能重新 start")
        fun_recall.stop()


def test_start_does_not_catch_up(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    reset_recall()
    write_chat(log, [{"ts": 500, "role": "主播", "text": "很久以前说过话"}])
    fun_recall.CHAT_LOG = log
    recall_calls: list = []
    with fake_bus() as bus, \
            mock.patch.object(fun_recall, "compose_recall",
                              side_effect=lambda rows, **_kwargs: recall_calls.append(rows) or "r1"):
        fun_recall._mark_started(1000)
        check(fun_recall._tick(1001) == "", "启动后立即补话")
        check(fun_recall._tick(1044) == "", "启动后未满一个间隔就补话")
        check(not recall_calls and not bus.calls, "启动补话前已经生成/排队")
        check(fun_recall._tick(1045) == "r1", "启动后满一个间隔没有正常发言")


def test_idle_bubble_user_activity(log: str) -> None:
    configure(frequency="normal", min_gap=45, recall=True)
    idle_bubble.CHAT_LOG = log
    idle_bubble._STATE.update({"started_at": 900.0, "last_post": 0.0,
                               "last_text": "", "last_topic": ""})
    write_chat(log, [
        {"ts": 1000, "role": "主播", "text": "用户"},
        {"ts": 1500, "role": "大肥鱼", "text": "AI"},
        {"ts": 1600, "role": "系统", "text": "系统"},
    ])
    with mock.patch.object(idle_bubble.game_profile, "idle_gap", return_value=100), \
            mock.patch.object(idle_bubble.game_profile, "idle_interval", return_value=60):
        check(idle_bubble._silent_for(1100) == 100,
              f"空闲静默没有按最后用户行算：{idle_bubble._silent_for(1100)}")
        check(idle_bubble._silent_for(1600) == 600,
              f"AI/系统行重置了空闲静默：{idle_bubble._silent_for(1600)}")
        os.utime(log, (1600, 1600))
        check(idle_bubble._silent_for(1600) == 600,
              f"文件 mtime 被当成用户活动：{idle_bubble._silent_for(1600)}")
        check(idle_bubble._due(1099) is False, "空闲不足 idle_gap 就到期")
        check(idle_bubble._due(1100) is True, "空闲满 idle_gap 却不到期")
        idle_bubble._STATE["last_post"] = 1080.0
        check(idle_bubble._due(1100) is False, "未到 idle_interval 就到期")
        check(idle_bubble._due(1150) is True, "到 idle_interval 却不到期")

    write_chat(log, [
        {"ts": 1050, "role": "大肥鱼", "text": "只有 AI"},
        {"ts": 1200, "role": "系统", "text": "只有系统"},
    ])
    idle_bubble._STATE.update({"started_at": 1000.0, "last_post": 0.0})
    check(idle_bubble._silent_for(1100) == 100,
          f"没有用户行时没有从启动时间算静默：{idle_bubble._silent_for(1100)}")
    check(idle_bubble._silent_for(1300) == 300,
          f"只有 AI/系统行时静默被重置：{idle_bubble._silent_for(1300)}")


def test_idle_bubble_model_wiring() -> None:
    configure(chat_provider="provider-x")
    reset_idle()
    conn = {"base": "https://fake.example/v1/", "key": "secret-key",
            "model": "fake-model"}
    picked: list[str] = []
    seen: list[tuple] = []
    vision: list[int] = []

    def pick(provider_id):
        picked.append(provider_id)
        return conn

    def request(conn_arg, prompt):
        seen.append((conn_arg, prompt))
        return "模型句"

    def vision_key():
        vision.append(1)
        return ""

    with mock.patch("lib.llm_pick.chat_conn", side_effect=pick), \
            mock.patch("lib.vision_key.zhipu_api_key", side_effect=vision_key), \
            mock.patch.object(idle_bubble, "_request_text",
                              side_effect=request, create=True):
        text = idle_bubble.compose({"day": 1, "season": "春"}, "weather")

    check(text == "模型句", f"空闲气泡没有用当前聊天模型：{text!r}")
    check(picked == ["provider-x"],
          f"没有按 llm.chat_provider 取连接：{picked}")
    check(seen and seen[0][0] == conn,
          f"没有把完整 base/key/model 传给请求：{seen}")
    check(not vision, "空闲气泡仍在读取视觉密钥")
    check(not hasattr(idle_bubble, "ZHIPU_BASE")
          and not hasattr(idle_bubble, "ZHIPU_TEXT_MODEL"),
          "空闲气泡仍固定智谱地址/模型")

    parts_fn = getattr(idle_bubble, "_request_parts", None)
    check(callable(parts_fn), "缺少可测的 _request_parts")
    if callable(parts_fn):
        parts = parts_fn(conn, "你好")
        check(parts["url"] == "https://fake.example/v1/chat/completions",
              f"请求地址没有来自完整 base：{parts['url']}")
        check(parts["headers"]["Authorization"] == "Bearer secret-key",
              f"请求没有使用完整 key：{parts['headers']}")
        body = json.loads(parts["body"].decode("utf-8"))
        check(body["model"] == "fake-model", f"请求没有使用完整 model：{body}")


def test_idle_bubble_model_backoff() -> None:
    configure(chat_provider="provider-x")
    reset_idle()
    conn = {"base": "https://fake.example/v1", "key": "k", "model": "m"}
    calls: list[int] = []

    def fail(*_args):
        calls.append(1)
        raise RuntimeError("模型不通")

    def compose_at(now: float) -> str:
        try:
            return idle_bubble.compose({"day": 1}, "weather", now=now)
        except TypeError:
            return idle_bubble.compose({"day": 1}, "weather")

    with mock.patch("lib.llm_pick.chat_conn", return_value=conn), \
            mock.patch("lib.vision_key.zhipu_api_key", return_value=""), \
            mock.patch.object(idle_bubble, "_request_text",
                              side_effect=fail, create=True):
        text = compose_at(1000)
        check(text == "", f"空闲气泡模型失败后仍拿模板冒充：{text!r}")
        check(len(calls) == 1,
              f"到期后没有请求模型：{len(calls)}")
        check(idle_bubble._STATE.get("model_failures") == 1,
              f"模型失败没有记账：{idle_bubble._STATE}")
        check(idle_bubble._STATE.get("model_next_at") == 1020,
              f"第一次失败后应等 20 秒：{idle_bubble._STATE.get('model_next_at')}")
        check(compose_at(1001) == "" and len(calls) == 1,
              "模型失败后每秒都在请求")
        check(compose_at(1019) == "" and len(calls) == 1,
              "未到 20 秒就重试模型")
        check(compose_at(1020) == "" and len(calls) == 2,
              "20 秒后没有重试模型")
        check(idle_bubble._STATE.get("model_next_at") == 1060,
              f"第二次失败后应等 40 秒：{idle_bubble._STATE.get('model_next_at')}")
        check(compose_at(1060) == "" and len(calls) == 3,
              "40 秒后没有重试模型")
        check(idle_bubble._STATE.get("model_next_at") == 1140,
              f"第三次失败后应等 80 秒：{idle_bubble._STATE.get('model_next_at')}")
        check(compose_at(1140) == "" and len(calls) == 4,
              "80 秒后没有重试模型")
        check(idle_bubble._STATE.get("model_next_at") == 1260,
              f"第四次失败后应封顶 120 秒：{idle_bubble._STATE.get('model_next_at')}")
        check(compose_at(1260) == "" and len(calls) == 5,
              "120 秒后没有重试模型")
        check(compose_at(1379) == "" and len(calls) == 5,
              "封顶退避期内仍在请求模型")
        check(compose_at(1380) == "" and len(calls) == 6,
              "封顶退避结束后没有重试模型")

    with mock.patch("lib.llm_pick.chat_conn", return_value=conn), \
            mock.patch("lib.vision_key.zhipu_api_key", return_value=""), \
            mock.patch.object(idle_bubble, "_request_text",
                              return_value="成功", create=True):
        check(compose_at(2000) == "成功", "空闲气泡模型成功时没有返回文本")
        check(idle_bubble._STATE.get("model_failures") == 0
              and idle_bubble._STATE.get("model_next_at") == 0.0,
              f"模型成功后没有清零退避：{idle_bubble._STATE}")

    delay = getattr(idle_bubble, "model_retry_delay", lambda _n: None)
    check([delay(n) for n in range(1, 5)] == [20, 40, 80, 120],
          f"空闲气泡模型退避序列不对：{[delay(n) for n in range(1, 5)]}")


def main() -> int:
    with tempfile.TemporaryDirectory() as tmp:
        settings.DATA_DIR = tmp
        settings.FILE = os.path.join(tmp, "settings.json")
        settings._LOCK_FILE = settings.FILE + ".lock"
        settings._cache.update({"mtime": None, "data": {}})
        log = os.path.join(tmp, "chat_log.jsonl")

        test_reply_performance_switch()
        test_speech_gate_uses_final_gap()
        test_activity_rate(tmp)
        test_interval_and_user_activity(log)
        test_no_user_no_speak(log)
        test_content_fallback(log)
        test_disable_during_generation(log)
        test_model_wiring()
        test_model_backoff()
        test_no_template_fallback()
        test_tick_model_backoff(log)
        test_post_results(log)
        test_start_stop()
        test_start_does_not_catch_up(log)
        test_idle_bubble_user_activity(log)
        test_idle_bubble_model_wiring()
        test_idle_bubble_model_backoff()

        fun_recall.CHAT_LOG = os.path.join(ROOT, "data", "chat_log.jsonl")

    if FAILURES:
        for item in FAILURES:
            print("  [失败]", item)
        return 1
    print("主动状态测试通过：开关 / 间隔 / 用户静默 / 模型退避 / 播放结果 / start-stop")
    return 0


if __name__ == "__main__":
    sys.exit(main())
