"""语音识别能力矩阵：协议能力、代码接入、密钥名和真实运行状态（离线）。

这个文件只测 `lib/asr_matrix.py` 的纯数据接口，不读密钥、不联网、不改配置：
- 能力行必须把「协议支持什么」「代码接了什么」「账号授权」分开；
- `wired` 表示任何路径已经有实现，`continuous` 表示持续 PCM 会话真的接进来了；
- 授权默认只能是「未检测」，只有 `/asr/state` 明确给出时才改变；
- 错误提示按厂商区分，同一个数字在不同厂商不能套同一句解释。

跑法：
    python -X utf8 tests/test_asr_matrix.py
"""
from __future__ import annotations

import copy
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import asr_matrix as matrix

FAILURES: list[str] = []

CAPABILITY_FIELDS = {
    "vendor",
    "mode",
    "service",
    "name",
    "wired",
    "continuous",
    "transport",
    "endpoint",
    "endpoint_default_ms",
    "endpoint_effective_ms",
    "max_sentence",
    "max_sentence_default_ms",
    "max_sentence_effective_ms",
    "keys",
    "session_limit",
    "session_limit_unit",
    "idle_timeout",
    "idle_timeout_unit",
}

RUNTIME_FIELDS = {
    "last_used",
    "last_used_at",
    "engine",
    "stream_active",
    "stream_engine",
    "desktop_active",
    "desktop_engine",
    "source",
}


def check(name: str, ok: bool, detail: object = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILURES.append(f"{name} → {detail}")


def case_service_table() -> None:
    print("[1] 现有 SERVICES 三元组和调用兼容")
    for key, value in matrix.SERVICES.items():
        check(f"{key} 仍是三元组", isinstance(value, tuple) and len(value) == 3, value)
        check(f"{key} 第三项是布尔", isinstance(value[2], bool), value)

    check("chain(auto) 仍是整条优先级链",
          matrix.chain("tencent", "stream") == [
              "tx_stream_2", "tx_stream_1", "tx_stream_generic"],
          matrix.chain("tencent", "stream"))
    check("chain(具体服务) 只返回它",
          matrix.chain("tencent", "stream", "tx_stream_1") == ["tx_stream_1"],
          matrix.chain("tencent", "stream", "tx_stream_1"))
    check("chain(未知服务) 回退整条链",
          matrix.chain("tencent", "stream", "not-a-service") == [
              "tx_stream_2", "tx_stream_1", "tx_stream_generic"],
          matrix.chain("tencent", "stream", "not-a-service"))
    check("summary(自动) 文案不变",
          matrix.summary("stream", "tencent", "auto")
          == "腾讯 · 实时语音识别 · 自动（按优先级）",
          matrix.summary("stream", "tencent", "auto"))
    check("summary(具体服务) 仍带服务名",
          matrix.summary("stream", "tencent", "tx_stream_2")
          == "腾讯 · 实时语音识别 · 实时语音识别 · 大模型 2.0",
          matrix.summary("stream", "tencent", "tx_stream_2"))


def case_rows_shape() -> None:
    print("[2] rows() 覆盖每个服务，字段齐全且不混入运行状态")
    rows = matrix.rows()
    expected = [service for services in matrix.MATRIX.values() for service in services]
    check("每个 MATRIX 服务恰好一行", [row["service"] for row in rows] == expected,
          [row["service"] for row in rows])
    check("没有重复服务", len({row["service"] for row in rows}) == len(rows),
          len(rows))
    for row in rows:
        missing = CAPABILITY_FIELDS - set(row)
        check(f"{row['service']} 字段齐全", not missing, sorted(missing))
        check(f"{row['service']} 厂商/模式/名字对",
              row["vendor"] in dict(matrix.VENDORS)
              and row["mode"] in dict(matrix.MODES)
              and row["name"] == matrix.SERVICES[row["service"]][0],
              (row["vendor"], row["mode"], row["name"]))
        check(f"{row['service']} wired 与 SERVICES 一致",
              row["wired"] is matrix.SERVICES[row["service"]][2],
              (row["wired"], matrix.SERVICES[row["service"]][2]))
        if not row["wired"]:
            check(f"{row['service']} 未接入不能声称持续实现",
                  row["continuous"] is False, row["continuous"])
        check(f"{row['service']} 不静态声称授权",
              "authorization" not in row and "authorized" not in row, sorted(row))
        check(f"{row['service']} 不混入 runtime",
              "runtime" not in row, sorted(row))
        check(f"{row['service']} keys 是名称不是值",
              isinstance(row["keys"], tuple)
              and all(isinstance(item, str) and item for item in row["keys"]),
              row["keys"])
        check(f"{row['service']} 没有把 mic.max_span 当 ASR 参数",
              "max_span" not in row, sorted(row))
        check(f"{row['service']} 会话限制单位明确",
              row["session_limit_unit"] == "s"
              and row["idle_timeout_unit"] == "s",
              (row["session_limit_unit"], row["idle_timeout_unit"]))
        if row["service"] == "xf_rtasr_llm":
            check("xf_rtasr_llm 记录官方会话限制",
                  row["idle_timeout"] == 15
                  and row["session_limit"] == 8 * 60 * 60,
                  (row["idle_timeout"], row["session_limit"]))
        else:
            check(f"{row['service']} 没证据的会话限制不编造",
                  row["session_limit"] is None and row["idle_timeout"] is None,
                  (row["session_limit"], row["idle_timeout"]))


def case_capability_values() -> None:
    print("[3] 每个服务的协议参数和真实接入状态")
    rtasr = matrix.capability("xf_rtasr_llm")
    check("xf_rtasr_llm 已接入", rtasr["wired"] is True, rtasr["wired"])
    check("xf_rtasr_llm 接的是持续 PCM", rtasr["continuous"] is True,
          rtasr["continuous"])
    check("xf_rtasr_llm transport=stream", rtasr["transport"] == "stream",
          rtasr["transport"])
    check("xf_rtasr_llm 断句为空=服务端自动",
          rtasr["endpoint"] == "" and rtasr["endpoint_default_ms"] is None,
          (rtasr["endpoint"], rtasr["endpoint_default_ms"]))
    check("xf_rtasr_llm 最长一句为空=服务端自动",
          rtasr["max_sentence"] == "" and rtasr["max_sentence_default_ms"] is None,
          (rtasr["max_sentence"], rtasr["max_sentence_default_ms"]))
    check("xf_rtasr_llm 官方会话限制按秒记录",
          rtasr["idle_timeout"] == 15
          and rtasr["session_limit"] == 8 * 60 * 60
          and rtasr["idle_timeout_unit"] == "s"
          and rtasr["session_limit_unit"] == "s",
          (rtasr["idle_timeout"], rtasr["session_limit"]))
    check("xf_rtasr_llm 密钥名",
          rtasr["keys"] == ("APPID", "APIKey", "APISecret"), rtasr["keys"])

    classic = matrix.capability("xf_iat_classic")
    check("xf_iat_classic 不是持续 PCM", classic["continuous"] is False,
          classic["continuous"])
    check("xf_iat_classic transport=ws_once", classic["transport"] == "ws_once",
          classic["transport"])
    check("xf_iat_classic 协议字段是 eos 且默认 2000",
          classic["endpoint"] == "eos"
          and classic["endpoint_default_ms"] == 2000
          and classic["endpoint_effective_ms"] == 2000,
          (classic["endpoint"], classic["endpoint_default_ms"],
           classic["endpoint_effective_ms"]))
    check("xf_iat_classic 没有最长一句参数",
          classic["max_sentence"] == ""
          and classic["max_sentence_default_ms"] is None
          and classic["max_sentence_effective_ms"] is None,
          (classic["max_sentence"], classic["max_sentence_default_ms"]))

    doubao = matrix.capability("db_stream")
    check("db_stream 是持续流式", doubao["continuous"] is True, doubao["continuous"])
    check("db_stream 保留 end_window_size=800",
          doubao["endpoint"] == "end_window_size"
          and doubao["endpoint_default_ms"] == 800
          and doubao["endpoint_effective_ms"] == 800,
          (doubao["endpoint"], doubao["endpoint_default_ms"],
           doubao["endpoint_effective_ms"]))
    check("db_stream 没有最长一句参数",
          doubao["max_sentence"] == "" and doubao["max_sentence_default_ms"] is None,
          (doubao["max_sentence"], doubao["max_sentence_default_ms"]))

    tencent = matrix.capability("tx_stream_2")
    check("腾讯流式默认字段是模块真实默认 1000/30000",
          tencent["endpoint"] == "vad_silence_time"
          and tencent["endpoint_default_ms"] == 1000
          and tencent["max_sentence"] == "max_speak_time"
          and tencent["max_sentence_default_ms"] == 30000,
          (tencent["endpoint"], tencent["endpoint_default_ms"],
           tencent["max_sentence"], tencent["max_sentence_default_ms"]))
    check("腾讯流式保留 mic/desktop 实测 600/8000",
          tencent["endpoint_effective_ms"] == 600
          and tencent["max_sentence_effective_ms"] == 8000,
          (tencent["endpoint_effective_ms"],
           tencent["max_sentence_effective_ms"]))
    check("腾讯流式不是 mic.max_span",
          tencent["max_sentence"] != "mic.max_span", tencent["max_sentence"])
    check("腾讯流式密钥名",
          tencent["keys"] == ("AppID", "SecretId", "SecretKey"), tencent["keys"])

    file_row = matrix.capability("db_file")
    check("db_file 是文件模式且不是持续 PCM",
          file_row["transport"] == "file" and file_row["continuous"] is False,
          (file_row["transport"], file_row["continuous"]))
    check("文件模式没有断句/最长一句参数",
          file_row["endpoint"] == "" and file_row["endpoint_default_ms"] is None
          and file_row["max_sentence"] == ""
          and file_row["max_sentence_default_ms"] is None,
          (file_row["endpoint"], file_row["max_sentence"]))

    tx_file = matrix.capability("tx_file_2")
    check("腾讯文件识别只需 SecretId/SecretKey",
          tx_file["keys"] == ("SecretId", "SecretKey"), tx_file["keys"])
    for service in ("tx_file_1", "tx_file_generic"):
        check(f"{service} 文件协议密钥名",
              matrix.capability(service)["keys"] == ("SecretId", "SecretKey"),
              matrix.capability(service)["keys"])

    for service in ("xf_iat_llm_2", "xf_iat_llm_1", "xf_iat_llm_multi",
                    "xf_iat_llm_dialect", "xf_file_fast", "xf_file_large"):
        row = matrix.capability(service)
        check(f"{service} 仍未接入", row["wired"] is False, row["wired"])
        check(f"{service} 不假装持续实现", row["continuous"] is False,
              row["continuous"])

    unknown = matrix.capability("no-such-service")
    check("未知服务返回安全空能力",
          unknown["wired"] is False and unknown["continuous"] is False
          and unknown["service"] == "no-such-service"
          and unknown["name"] == "no-such-service"
          and unknown["keys"] == () and unknown["vendor"] == ""
          and unknown["mode"] == ""
          and unknown["endpoint_effective_ms"] is None
          and unknown["max_sentence_effective_ms"] is None
          and unknown["session_limit_unit"] == "s"
          and unknown["idle_timeout_unit"] == "s",
          unknown)


def case_services_merge() -> None:
    print("[4] services() 合并能力字段且不破坏旧字段")
    items = matrix.services("xunfei", "stream")
    check("讯飞流式 6 项", len(items) == 6, len(items))
    check("顺序不变", [item["key"] for item in items] == matrix.MATRIX[
        ("xunfei", "stream")], [item["key"] for item in items])
    for item in items:
        for field in ("key", "name", "note", "wired"):
            check(f"{item['key']} 保留旧字段 {field}", field in item, sorted(item))
        missing = CAPABILITY_FIELDS - set(item)
        check(f"{item['key']} 合并能力字段", not missing, sorted(missing))
        cap = matrix.capability(item["key"])
        check(f"{item['key']} 合并值与 capability 一致",
              all(item[field] == cap[field] for field in CAPABILITY_FIELDS),
              {field: (item[field], cap[field]) for field in CAPABILITY_FIELDS
               if item[field] != cap[field]})
        check(f"{item['key']} 不混入运行状态",
              "authorization" not in item and "runtime" not in item, sorted(item))
    check("未知厂商/模式返回空清单",
          matrix.services("nope", "stream") == [], matrix.services("nope", "stream"))


def case_copies() -> None:
    print("[5] 调用方修改返回值不能污染矩阵")
    row = matrix.capability("tx_stream_2")
    row["continuous"] = "changed"
    row["keys"] = ()
    check("capability 每次返回新字典",
          matrix.capability("tx_stream_2")["continuous"] is True
          and matrix.capability("tx_stream_2")["keys"]
          == ("AppID", "SecretId", "SecretKey"),
          matrix.capability("tx_stream_2"))
    rows = matrix.rows()
    rows[0]["name"] = "changed"
    check("rows 每次返回新行", matrix.rows()[0]["name"] != "changed",
          matrix.rows()[0]["name"])
    items = matrix.services("tencent", "stream")
    items[0]["wired"] = False
    check("services 每次返回新项", matrix.services("tencent", "stream")[0]["wired"] is True,
          matrix.services("tencent", "stream")[0]["wired"])


def case_runtime_rows() -> None:
    print("[6] runtime_rows 只合并 /asr/state 的真实状态")
    check("授权默认值是未检测",
          matrix.AUTHORIZATION_UNDETECTED == "未检测",
          matrix.AUTHORIZATION_UNDETECTED)
    empty = {row["service"]: row for row in matrix.runtime_rows(None)}
    check("空状态也是完整 16 行", len(empty) == len(matrix.rows()), len(empty))
    for row in empty.values():
        check(f"{row['service']} 默认未检测",
              row["authorization"] == "未检测", row["authorization"])
        check(f"{row['service']} 默认没有运行状态",
              row["runtime"] == {"last_used": False, "last_used_at": None,
                                 "engine": "", "stream_active": False,
                                 "stream_engine": "", "desktop_active": False,
                                 "desktop_engine": "", "source": ""},
              row["runtime"])
        check(f"{row['service']} 运行字段齐全",
              RUNTIME_FIELDS <= set(row["runtime"]), sorted(row["runtime"]))

    state = {
        "last_route": {"vendor": "tencent", "mode": "stream",
                       "service": "tx_stream_2", "engine": "16k_zh_en_2.0",
                       "at": 1700000000.5},
        "asr": {"vendor": "tencent", "mode": "stream",
                "service": "tx_stream_2", "chain": ["tx_stream_2"]},
        "stream_active": True,
        "stream_requested": True,
    }
    original = copy.deepcopy(state)
    rows = {row["service"]: row for row in matrix.runtime_rows(state)}
    check("输入状态没被修改", state == original, state)
    used = rows["tx_stream_2"]["runtime"]
    check("last_route 命中的服务是上次使用",
          used["last_used"] is True and used["last_used_at"] == 1700000000.5
          and used["engine"] == "16k_zh_en_2.0", used)
    check("当前流式会话只标真实选中项",
          used["stream_active"] is True, used)
    check("没有 stream_engine 时不编造引擎",
          used["stream_engine"] == "", used)
    check("同厂商其它服务不冒充当前项",
          rows["tx_stream_1"]["runtime"]["last_used"] is False
          and rows["tx_stream_1"]["runtime"]["stream_active"] is False,
          rows["tx_stream_1"]["runtime"])
    check("只凭 last_route 不声称已授权",
          all(row["authorization"] == "未检测" for row in rows.values()),
          {row["service"]: row["authorization"] for row in rows.values()
           if row["authorization"] != "未检测"})

    auth_state = {"authorization": {"tx_stream_2": "已授权", "db_stream": False}}
    auth_rows = {row["service"]: row for row in matrix.runtime_rows(auth_state)}
    check("状态明确给出授权才显示已授权",
          auth_rows["tx_stream_2"]["authorization"] == "已授权",
          auth_rows["tx_stream_2"]["authorization"])
    check("False 状态映射为未授权",
          auth_rows["db_stream"]["authorization"] == "未授权",
          auth_rows["db_stream"]["authorization"])
    check("其它服务仍是未检测",
          auth_rows["tx_stream_1"]["authorization"] == "未检测",
          auth_rows["tx_stream_1"]["authorization"])

    true_state = {"authorization": {"tx_stream_2": True}}
    true_rows = {row["service"]: row for row in matrix.runtime_rows(true_state)}
    check("布尔 True 映射为已授权",
          true_rows["tx_stream_2"]["authorization"] == "已授权",
          true_rows["tx_stream_2"]["authorization"])

    auto_state = {"stream_active": True,
                  "asr": {"vendor": "tencent", "mode": "stream",
                          "service": "auto"}}
    auto_rows = {row["service"]: row for row in matrix.runtime_rows(auto_state)}
    check("auto 时不猜哪一项在跑",
          not any(row["runtime"]["stream_active"] for row in auto_rows.values()),
          {row["service"]: row["runtime"]["stream_active"]
           for row in auto_rows.values() if row["runtime"]["stream_active"]})

    one_state = {"stream_active": True,
                 "asr": {"vendor": "tencent", "mode": "stream",
                         "service": "tx_stream_1"}}
    one_rows = {row["service"]: row for row in matrix.runtime_rows(one_state)}
    check("明确选中项才标 stream_active",
          one_rows["tx_stream_1"]["runtime"]["stream_active"] is True
          and one_rows["tx_stream_2"]["runtime"]["stream_active"] is False,
          (one_rows["tx_stream_1"]["runtime"],
           one_rows["tx_stream_2"]["runtime"]))

    actual_state = {"stream_active": True,
                    "asr": {"vendor": "tencent", "mode": "stream",
                            "service": "auto"},
                    "stream_service": "tx_stream_2",
                    "stream_engine": "16k_zh_en_2.0"}
    actual_rows = {row["service"]: row
                   for row in matrix.runtime_rows(actual_state)}
    check("auto 时按 stream_service 标真实运行项",
          actual_rows["tx_stream_2"]["runtime"]["stream_active"] is True
          and actual_rows["tx_stream_2"]["runtime"]["stream_engine"]
          == "16k_zh_en_2.0",
          actual_rows["tx_stream_2"]["runtime"])
    check("auto 时没有 stream_service 的服务不冒充",
          actual_rows["tx_stream_1"]["runtime"]["stream_active"] is False,
          actual_rows["tx_stream_1"]["runtime"])
    check("建连/运行不等于已授权",
          actual_rows["tx_stream_2"]["authorization"] == "未检测",
          actual_rows["tx_stream_2"]["authorization"])

    no_service_state = {"stream_active": True,
                        "asr": {"vendor": "tencent", "mode": "stream",
                                "service": "auto"},
                        "stream_engine": "16k_zh_en_2.0"}
    no_service_rows = {row["service"]: row
                       for row in matrix.runtime_rows(no_service_state)}
    check("auto 只有引擎没有服务时不猜",
          not any(row["runtime"]["stream_active"]
                  for row in no_service_rows.values()),
          {row["service"]: row["runtime"]["stream_active"]
           for row in no_service_rows.values()
           if row["runtime"]["stream_active"]})

    desktop_state = {"desktop": {"active": True, "service": "tx_stream_1",
                                 "engine": "16k_zh", "provider": "tencent"},
                     "authorization": {"tx_stream_1": "已授权"}}
    desktop_rows = {row["service"]: row
                    for row in matrix.runtime_rows(desktop_state)}
    desktop = desktop_rows["tx_stream_1"]["runtime"]
    check("电脑声音按 desktop.service 标运行",
          desktop["desktop_active"] is True
          and desktop["desktop_engine"] == "16k_zh", desktop)
    check("电脑声音运行项不影响麦克风流式标记",
          desktop["stream_active"] is False, desktop)
    check("电脑声音运行项按真实 authorization 授权",
          desktop_rows["tx_stream_1"]["authorization"] == "已授权",
          desktop_rows["tx_stream_1"]["authorization"])
    check("没有 desktop.active 时不把配置当运行",
          all(row["runtime"]["desktop_active"] is False
              for row in matrix.runtime_rows(
                  {"desktop": {"service": "tx_stream_1",
                               "engine": "16k_zh"}})),
          "desktop.active 缺失仍标运行")

    mismatch_state = {"last_route": {"vendor": "xunfei", "mode": "stream",
                                     "service": "tx_stream_2", "at": 1}}
    mismatch_rows = {row["service"]: row
                     for row in matrix.runtime_rows(mismatch_state)}
    check("厂商不一致时不把同键服务当上次使用",
          mismatch_rows["tx_stream_2"]["runtime"]["last_used"] is False,
          mismatch_rows["tx_stream_2"]["runtime"])

    no_vendor_state = {"last_route": {"service": "tx_stream_2", "at": 2}}
    no_vendor_rows = {row["service"]: row
                      for row in matrix.runtime_rows(no_vendor_state)}
    check("last_route 缺厂商时按服务键匹配",
          no_vendor_rows["tx_stream_2"]["runtime"]["last_used"] is True,
          no_vendor_rows["tx_stream_2"]["runtime"])

    for bad in (None, [], "x", 3, {"last_route": "bad", "asr": [],
                                   "authorization": []}):
        try:
            bad_rows = matrix.runtime_rows(bad)
        except Exception as error:  # noqa: BLE001 - 纯函数不能因脏状态抛
            check(f"脏状态 {bad!r} 不抛异常", False,
                  f"{type(error).__name__}: {error}")
            continue
        check(f"脏状态 {bad!r} 仍有完整行", len(bad_rows) == len(matrix.rows()),
              len(bad_rows))


def case_explain() -> None:
    print("[7] explain 按厂商区分错误，保留原始错误码")

    def expect(name: str, text: str, vendor: str, *words: str,
               absent: tuple = ()) -> None:
        hint = matrix.explain(text, vendor=vendor)
        check(f"{name} 有解释", bool(hint), hint)
        for word in words:
            check(f"{name} 含「{word}」", word in hint, hint)
        for word in absent:
            check(f"{name} 不含「{word}」", word not in hint, hint)

    def expect_empty(name: str, text: str, vendor: str) -> None:
        hint = matrix.explain(text, vendor=vendor)
        check(f"{name} 不套别家错误码", hint == "", hint)

    expect("腾讯 4004", "4004 资源包耗尽", "tencent",
           "额度", "4004", absent=("讯飞", "参数"))
    expect("腾讯 4002", "code=4002 欠费", "tencent",
           "鉴权", "签名", "4002", absent=("欠费", "额度", "未开通"))
    expect("腾讯 4002 鉴权原文", "4002 authentication failed", "tencent",
           "鉴权", "4002", absent=("欠费", "额度", "未开通"))
    expect("腾讯 4002 夹带资源包字面", "4002 资源包耗尽", "tencent",
           "鉴权", "4002", absent=("额度", "欠费", "未开通"))
    expect("腾讯 4003", "4003 appid not subscribed", "tencent",
           "未开通", "4003", absent=("欠费", "额度"))
    expect("腾讯 4003 夹带欠费字面", "4003 欠费", "tencent",
           "未开通", "4003", absent=("欠费", "额度"))
    expect("腾讯 4005", "4005 欠费", "tencent", "欠费", "4005",
           absent=("额度", "未开通"))
    expect("腾讯 4001", "4001 param error", "tencent", "参数", "4001")
    expect("腾讯 4006", "4006 timeout", "tencent", "超时", "4006")
    expect("腾讯 4007", "4007 audio data error", "tencent", "音频数据", "4007")
    expect("腾讯 4008", "4008 audio too long", "tencent", "时长", "4008")
    # 4008 还可能是客户端 15 秒没发音频；有真实文本时必须按证据说明，
    # 不能一律写成“音频时长超限”。
    expect("腾讯 4008 客户端久未发音频",
           "4008 客户端超过15秒未发送音频", "tencent",
           "15", "未发送音频", "4008", absent=("时长超限",))
    expect("腾讯 4008 客户端久未发音频（无码）",
           "客户端超过15秒未发送音频", "tencent",
           "15", "未发送音频", absent=("时长超限", "4008"))
    expect("腾讯 4009", "4009 empty audio", "tencent", "为空", "4009")
    expect("腾讯 4010", "4010 sample rate", "tencent", "采样率", "4010")
    expect("腾讯 4011", "4011 channel", "tencent", "声道", "4011")
    expect("腾讯 4012", "4012 format", "tencent", "格式", "4012")
    expect("腾讯 4013", "4013 encoding", "tencent", "编码", "4013")
    expect("腾讯 4014", "4014 too large", "tencent", "过大", "4014")
    expect("腾讯 4015", "4015 too small", "tencent", "过小", "4015")
    expect("腾讯 4016", "4016 too many packets", "tencent", "分片", "4016")
    expect("腾讯 4017", "4017 not continuous", "tencent", "不连续", "4017")
    expect("腾讯 4018", "4018 incomplete", "tencent", "不完整", "4018")
    expect("腾讯 AuthFailure", "AuthFailure", "tencent", "签", "AuthFailure")
    expect("腾讯 UserHasNoAmount", "UserHasNoAmount", "tencent",
           "额度", "UserHasNoAmount")
    expect("原始 token 不被请求号盖掉", "req 123456 UserHasNoAmount", "tencent",
           "UserHasNoAmount", absent=("123456",))
    expect("有错误码时保留错误码", "req 123456 资源包耗尽 4004", "tencent",
           "4004", absent=("123456",))
    expect("文字错误保留原文", "req 123456 签名过期", "tencent",
           "签名过期", absent=("123456",))
    expect("腾讯 UserNotRegistered", "UserNotRegistered", "tencent",
           "未开通", "UserNotRegistered")
    expect("腾讯 403", "403 Forbidden", "tencent", "403", "权限")

    expect("讯飞 11201", "11201 licc failed", "xunfei",
           "未授权", "11201", absent=("额度",))
    expect("讯飞 licc failed", "licc failed", "xunfei",
           "未开通", "licc failed")
    expect("讯飞 35001", "35001 auth failed", "xunfei",
           "鉴权", "35001", absent=("未开通", "额度"))
    expect("讯飞 35002", "35002 quota", "xunfei", "额度", "35002")
    expect("讯飞 35030", "35030 signature expired", "xunfei",
           "签名", "35030")
    expect("讯飞 100002", "100002 signature error", "xunfei",
           "签名", "100002")
    expect("讯飞 100019", "100019 language not opened", "xunfei",
           "未开通", "语种", "100019")
    expect("讯飞 100020", "100020 account mismatch", "xunfei",
           "账号", "不匹配", "100020")
    expect("讯飞 10163", "10163 param validate error", "xunfei",
           "协议", "10163")
    expect("讯飞 100001", "100001 upload speed", "xunfei",
           "流控", "100001")

    expect("豆包 403", "403 resource id invalid", "doubao",
           "资源号", "403", absent=("未开通",))
    expect("豆包 401", "401 unauthorized", "doubao", "鉴权", "401")

    expect_empty("讯飞 4004 不套腾讯额度", "4004 资源包耗尽", "xunfei")
    expect_empty("讯飞 4002 不套腾讯鉴权", "4002", "xunfei")
    expect_empty("腾讯 4001 不套讯飞", "4001", "xunfei")
    expect_empty("腾讯 11201 不套讯飞", "11201 licc failed", "tencent")
    expect_empty("腾讯 35001 不套讯飞", "35001", "tencent")
    expect_empty("腾讯 100002 不套讯飞签名", "100002", "tencent")
    expect_empty("腾讯 35030 不套讯飞签名", "35030", "tencent")
    expect_empty("豆包 4002 不套腾讯鉴权", "4002 欠费", "doubao")

    expect("通用 UserHasNoAmount", "UserHasNoAmount", "", "额度",
           "UserHasNoAmount")
    expect("通用 UserNotRegistered", "UserNotRegistered", "", "未开通",
           "UserNotRegistered")
    expect("通用 AuthFailure", "AuthFailure", "", "签", "AuthFailure")
    expect("通用 429", "HTTP 429", "", "流控", "429")
    expect("通用 403 不硬判未开通", "HTTP 403", "", "403",
           absent=("未开通",))
    expect("代码侧未接入", "所选服务 xf_file_fast 尚未接入", "xunfei",
           "未接入", absent=("额度", "密钥"))
    expect("协议不支持", "Not support this engine", "tencent",
           "不支持", "Not support")
    expect("通用未授权字面", "当前应用未授权", "", "未授权",
           absent=("额度", "密钥", "欠费"))
    expect("通用未开通字面", "服务未开通", "", "未开通",
           absent=("额度", "欠费"))
    expect("通用密钥字面", "invalid api key", "", "密钥", "invalid api key")
    expect("通用额度字面", "quota exceeded", "", "额度", "quota exceeded",
           absent=("欠费",))
    expect("通用欠费字面", "账号欠费", "", "欠费", absent=("额度",))
    expect("通用流控字面", "rate limit exceeded", "", "流控",
           "rate limit exceeded")

    hinted = matrix.explain("腾讯云返回 4004 资源包耗尽")
    check("没传厂商时能从原文认出腾讯",
          "额度" in hinted and "4004" in hinted, hinted)
    hinted = matrix.explain("讯飞返回错误 11201 licc failed")
    check("没传厂商时能从原文认出讯飞",
          "未授权" in hinted and "11201" in hinted, hinted)
    hinted = matrix.explain("豆包 HTTP 403 资源号不对")
    check("没传厂商时能从原文认出豆包",
          "资源号" in hinted and "403" in hinted, hinted)
    check("认不出的错误原样留给调用方",
          matrix.explain("some unknown failure") == "",
          matrix.explain("some unknown failure"))
    check("空消息返回空提示", matrix.explain("") == "", matrix.explain(""))


def case_error_kind() -> None:
    print("[8] error_kind 按厂商原始码分类，不读翻译结果")
    unauthorized = matrix.ERROR_UNAUTHORIZED
    credentials = matrix.ERROR_CREDENTIALS
    quota = matrix.ERROR_QUOTA
    protocol = matrix.ERROR_PROTOCOL
    unknown = matrix.ERROR_UNKNOWN

    check("分类常量值", (unauthorized, credentials, quota, protocol, unknown)
          == ("unauthorized", "credentials", "quota", "protocol", "unknown"),
          (unauthorized, credentials, quota, protocol, unknown))
    for kind, label in ((unauthorized, "未授权"), (credentials, "密钥错误"),
                        (quota, "额度不足"), (protocol, "协议不支持")):
        check(f"Authorization 文案 {kind}",
              matrix.ERROR_KIND_LABELS.get(kind) == label,
              matrix.ERROR_KIND_LABELS.get(kind))

    cases = (
        # 腾讯：4002 鉴权/签名，4003 未开通，4004/4005 额度/欠费，
        # 4001/4006-4018 参数/音频协议错误；数字码优先于文字里的“欠费”。
        ("4002", "tencent", credentials),
        ("code=4002 欠费", "tencent", credentials),
        ("AuthFailure", "tencent", credentials),
        ("签名过期", "tencent", credentials),
        ("4003", "tencent", unauthorized),
        ("4003 欠费", "tencent", unauthorized),
        ("4004", "tencent", quota),
        ("4005", "tencent", quota),
        ("4004 欠费", "tencent", quota),
        ("4001 param error", "tencent", protocol),
        ("4006 timeout", "tencent", protocol),
        ("4007 audio data", "tencent", protocol),
        ("4008 audio too long", "tencent", protocol),
        ("4016 too many packets", "tencent", protocol),
        ("4018 incomplete", "tencent", protocol),
        ("403 Forbidden", "tencent", unauthorized),
        # 讯飞：11200/11201/100019 未授权，35001/35030/100002/100020 密钥，
        # 35002 额度，10163 协议。
        ("11200", "xunfei", unauthorized),
        ("11201 licc failed", "xunfei", unauthorized),
        ("100019 language", "xunfei", unauthorized),
        ("35001", "xunfei", credentials),
        ("35030 signature expired", "xunfei", credentials),
        ("100002 signature error", "xunfei", credentials),
        ("100020 account mismatch", "xunfei", credentials),
        ("35002 quota", "xunfei", quota),
        ("10163 param validate", "xunfei", protocol),
        ("licc failed", "xunfei", unauthorized),
        # 豆包：401 密钥，403 资源号/接口不匹配=协议，429 额度；
        # 403 不能因为“未授权”三个字就改判未授权。
        ("401 unauthorized", "doubao", credentials),
        ("403 resource id invalid", "doubao", protocol),
        ("403 资源号不对", "doubao", protocol),
        ("403 未授权", "doubao", protocol),
        ("429 rate limit", "doubao", quota),
        ("invalid api key", "doubao", credentials),
        ("quota exceeded", "doubao", quota),
        # 没有厂商时：数字码不猜；通用 401/429 按 HTTP 语义；
        # 403 保持 unknown，绝不统一算未授权。
        ("4002", "", unknown),
        ("4004", "", unknown),
        ("403", "", unknown),
        ("401", "", credentials),
        ("429", "", quota),
        ("未授权", "", unauthorized),
        ("密钥无效", "", credentials),
        ("账号欠费", "", quota),
        ("额度不足", "", quota),
        ("Not support this engine", "", protocol),
        ("所选服务 xf_file_fast 尚未接入", "", protocol),
        ("音频数据不完整", "", protocol),
        ("some unknown failure", "", unknown),
        ("", "", unknown),
        # 原文里写明厂商时能认出；跨厂商错误码不套用。
        ("腾讯云 4002", "", credentials),
        ("讯飞 11201", "", unauthorized),
        ("豆包 403", "", protocol),
        ("讯飞 403", "", unknown),
        ("4002", "xunfei", unknown),
        ("4004", "doubao", unknown),
        ("11201", "tencent", unknown),
        ("100002", "tencent", unknown),
        ("35030", "tencent", unknown),
        ("403", "xunfei", unknown),
        # 请求号/追踪号不是错误码，不能盖掉明确的签名文本。
        ("req 123456 签名过期", "tencent", credentials),
        ("req 123456 签名过期", "", credentials),
        ("req 123456 4002", "tencent", credentials),
        ("req 123456 4004 资源包", "xunfei", unknown),
    )
    for text, vendor, want in cases:
        got = matrix.error_kind(text, vendor=vendor)
        check(f"error_kind({text!r}, {vendor!r}) -> {want}",
              got == want, got)

    real_explain = matrix.explain

    def forbidden(*_args, **_kwargs):
        raise AssertionError("error_kind 不能调用 explain")

    matrix.explain = forbidden
    try:
        got = matrix.error_kind("4002 欠费", vendor="tencent")
        check("error_kind 不依赖 explain 翻译结果", got == credentials, got)
    finally:
        matrix.explain = real_explain


def main() -> int:
    case_service_table()
    case_rows_shape()
    case_capability_values()
    case_services_merge()
    case_copies()
    case_runtime_rows()
    case_explain()
    case_error_kind()
    print()
    if FAILURES:
        print(f"失败 {len(FAILURES)} 项：")
        for item in FAILURES:
            print(" -", item)
        return 1
    print("语音识别能力矩阵测试通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
