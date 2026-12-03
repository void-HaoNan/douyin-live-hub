"""语音识别唯一能力矩阵：模式 × 厂商 × 服务，以及优先级、运行状态和错误提示。

用户要求（2026-11-14 / 2026-11-17 M5）：
- 每个厂商只认一套密钥，不做多套密钥适配；
- 服务用不了就把厂商返回的错误原样提示出来，用户自己换密钥/换引擎；
- 设置里能选「模式（录音文件转写 / 实时语音识别）→ 厂商 → 服务」；
- 协议能力、代码接入、账号授权必须分开，不能把「已填密钥」当成「已开通」。

这里只提供纯数据/纯函数：
1. SERVICES / MATRIX 保留原有三元组和优先级；
2. capability() / rows() / services() 给出协议参数、协议默认与实测默认
   （default/effective）、会话限制单位、接入路径和密钥名称；
3. chain() / summary() 保持旧调用兼容；
4. runtime_rows(asr_state) 只合并 /asr/state 的真实运行项（stream_service/
   stream_engine、desktop.service/engine/active），授权默认「未检测」；
5. explain(message, vendor) 按厂商解释错误，保留原始错误码，不跨厂商套用；
6. error_kind(message, vendor) 只按厂商原始错误码/明确协议文本分类，
   ERROR_KIND_LABELS 供 Authorization 输出四类授权文案。
"""
from __future__ import annotations

import re

# 模式
MODE_FILE = "file"
MODE_STREAM = "stream"
MODES = [(MODE_FILE, "录音文件转写"), (MODE_STREAM, "实时语音识别")]

# 厂商
VENDOR_XUNFEI = "xunfei"
VENDOR_DOUBAO = "doubao"
VENDOR_TENCENT = "tencent"
VENDORS = [(VENDOR_XUNFEI, "讯飞"), (VENDOR_DOUBAO, "豆包"), (VENDOR_TENCENT, "腾讯")]

# 服务定义：key -> (名称, 说明, 是否已接入)
SERVICES = {
    # ---- 讯飞：一套密钥（APPID / APIKey / APISecret）----
    "xf_rtasr_llm": ("实时语音转写大模型", "大模型实时转写，中英 + 202 种方言", True),
    "xf_iat_llm_2": ("语音听写大模型 2.0", "听写大模型 2.0", False),
    "xf_iat_llm_1": ("语音听写大模型 1.0", "听写大模型 1.0", False),
    "xf_iat_llm_multi": ("语音听写大模型（多语种）", "多语种听写大模型", False),
    "xf_iat_llm_dialect": ("语音听写大模型（方言）", "方言听写大模型", False),
    "xf_iat_classic": ("语音听写（经典）", "经典听写接口，几乎每个账号都有", True),
    "xf_file_fast": ("录音文件转写大模型（极速版）", "文件转写，速度快", False),
    "xf_file_large": ("录音文件转写大模型", "文件转写，质量优先", False),
    # ---- 豆包：一套密钥（APPID + Access Token）----
    "db_stream": ("流式语音识别 2.0", "边推边出字", True),
    "db_file": ("录音文件识别 2.0", "整段文件识别", True),
    # ---- 腾讯：流式要 AppID+SecretId+SecretKey；文件识别只要 SecretId+SecretKey ----
    "tx_stream_2": ("实时语音识别 · 大模型 2.0", "16k_zh_en_2.0，抗噪最强", True),
    "tx_stream_1": ("实时语音识别 · 大模型 1.0", "16k_zh_en / 8k_zh_large", True),
    "tx_stream_generic": ("实时语音识别 · 通用引擎", "16k_zh，免费额度通常在这里", True),
    "tx_file_2": ("录音文件识别 · 大模型 2.0", "16k_zh_en_2.0", True),
    "tx_file_1": ("录音文件识别 · 大模型 1.0", "16k_zh_en / 8k_zh_large", True),
    "tx_file_generic": ("录音文件识别 · 通用引擎", "16k_zh", True),
}

# 厂商 × 模式 → 全部服务（按优先级从高到低）
MATRIX = {
    (VENDOR_XUNFEI, MODE_STREAM): ["xf_rtasr_llm", "xf_iat_llm_2", "xf_iat_llm_1",
                                   "xf_iat_llm_multi", "xf_iat_llm_dialect", "xf_iat_classic"],
    (VENDOR_XUNFEI, MODE_FILE): ["xf_file_fast", "xf_file_large"],
    (VENDOR_DOUBAO, MODE_STREAM): ["db_stream"],
    (VENDOR_DOUBAO, MODE_FILE): ["db_file"],
    (VENDOR_TENCENT, MODE_STREAM): ["tx_stream_2", "tx_stream_1", "tx_stream_generic"],
    (VENDOR_TENCENT, MODE_FILE): ["tx_file_2", "tx_file_1", "tx_file_generic"],
}

AUTO = "auto"

#: 原始错误分类（给 Authorization/界面用）；不替代真实授权探测。
ERROR_UNAUTHORIZED = "unauthorized"
ERROR_CREDENTIALS = "credentials"
ERROR_QUOTA = "quota"
ERROR_PROTOCOL = "protocol"
ERROR_UNKNOWN = "unknown"

ERROR_KIND_LABELS = {
    ERROR_UNAUTHORIZED: "未授权",
    ERROR_CREDENTIALS: "密钥错误",
    ERROR_QUOTA: "额度不足",
    ERROR_PROTOCOL: "协议不支持",
    ERROR_UNKNOWN: "未分类",
}

#: 错误码/关键字只在所属厂商内解释；同一数字在别家不能套同一句。
#: 每条模板必须带 {code}，把厂商原始错误码/原始 token 保留给用户。
_VENDOR_RULES = {
    VENDOR_XUNFEI: (
        (
            r"(?<!\d)(11201)(?!\d)|licc\s*failed",
            (
                "当前应用未授权或未开通这个服务（讯飞原始错误码 {code}）；"
                "这是账号授权问题，不是密钥填错"
            ),
        ),
        (
            r"(?<!\d)(35001)(?!\d)",
            (
                "鉴权失败：APPID / APIKey / APISecret 不匹配或已失效"
                "（讯飞原始错误码 {code}）"
            ),
        ),
        (
            r"(?<!\d)(35002)(?!\d)",
            "额度不足：资源包用量已完（讯飞原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(35030)(?!\d)|(?<!\d)(100002)(?!\d)",
            (
                "签名错误或已过期（讯飞原始错误码 {code}）；"
                "检查 APIKey / APISecret 与签名时间"
            ),
        ),
        (
            r"(?<!\d)(100019)(?!\d)",
            (
                "当前应用未开通该语种（讯飞原始错误码 {code}）；"
                "去控制台开通对应语种服务"
            ),
        ),
        (
            r"(?<!\d)(100020)(?!\d)",
            (
                "账号不匹配（讯飞原始错误码 {code}）；"
                "检查 APPID 与当前账号是否一致"
            ),
        ),
        (
            r"(?<!\d)(10163)(?!\d)",
            (
                "协议帧或参数不被支持（讯飞原始错误码 {code}）；"
                "这个接口不能加 seq 等字段"
            ),
        ),
        (
            r"(?<!\d)(100001)(?!\d)",
            (
                "上传速度超限触发流控（讯飞原始错误码 {code}）；"
                "降低发送速度后重试"
            ),
        ),
    ),
    VENDOR_TENCENT: (
        # 先按明确的数字错误码分类，避免 4002 原文里出现“资源包/欠费”
        # 就被后面的字面规则套成额度或欠费。
        (
            r"(?<!\d)(4002)(?!\d)|签名过期",
            (
                "鉴权失败或签名错误（腾讯原始错误码 {code}）；"
                "检查 SecretId / SecretKey 与签名参数"
            ),
        ),
        (
            r"(?<!\d)(4003)(?!\d)",
            (
                "AppID 服务未开通或未授权（腾讯原始错误码 {code}）；"
                "去控制台开通对应服务"
            ),
        ),
        (
            r"(?<!\d)(4005)(?!\d)|欠费",
            "账号欠费（腾讯原始错误码 {code}）；充值后再试",
        ),
        (
            (
                r"(?<!\d)(UserHasNoAmount)(?!\w)|(?<!\d)(4004)(?!\d)"
                r"|Resource\s*pack|资源包"
            ),
            "额度不足：资源包耗尽（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4001)(?!\d)",
            "请求参数不合法（腾讯原始错误码 {code}）；检查引擎名和请求参数",
        ),
        (
            r"(?<!\d)(4006)(?!\d)",
            "请求超时（腾讯原始错误码 {code}）；稍后重试或缩短音频",
        ),
        (
            r"(?<!\d)(4007)(?!\d)",
            "音频数据错误（腾讯原始错误码 {code}）；检查音频格式和分片",
        ),
        (
            (
                r"(?<!\d)(4008)(?!\d)[^\n]{0,80}"
                r"客户端超过\s*15\s*秒未发送音频"
            ),
            (
                "客户端超过 15 秒未发送音频（腾讯原始错误码 {code}）；"
                "检查音频推流是否中断或需要重连"
            ),
        ),
        (
            r"客户端超过\s*15\s*秒未发送音频",
            (
                "客户端超过 15 秒未发送音频（腾讯原始信息：{code}）；"
                "检查音频推流是否中断或需要重连"
            ),
        ),
        (
            r"(?<!\d)(4008)(?!\d)",
            "音频时长超限（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4009)(?!\d)",
            "音频数据为空（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4010)(?!\d)",
            "音频采样率错误（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4011)(?!\d)",
            "音频声道数错误（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4012)(?!\d)",
            "音频格式错误（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4013)(?!\d)",
            "音频编码错误（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4014)(?!\d)",
            "音频数据过大（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4015)(?!\d)",
            "音频数据过小（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4016)(?!\d)",
            "音频分片太密触发流控（腾讯原始错误码 {code}）；放慢分片发送",
        ),
        (
            r"(?<!\d)(4017)(?!\d)",
            "音频数据不连续（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(4018)(?!\d)",
            "音频数据不完整（腾讯原始错误码 {code}）",
        ),
        (
            r"(?<!\d)(AuthFailure)(?!\w)",
            "鉴权/签名失败（腾讯原始错误码 {code}）；检查密钥与地域",
        ),
        (
            r"(?<!\d)(UserNotRegistered)(?!\w)",
            (
                "服务未开通或未授权（腾讯原始错误码 {code}）；"
                "去控制台开通语音识别"
            ),
        ),
        (
            r"Not\s+support",
            "这个接口不支持该引擎或协议（腾讯原始信息：{code}）",
        ),
        (
            r"(?<!\d)(403)(?!\d)",
            "没有权限或服务未开通（腾讯原始 HTTP {code}）",
        ),
        (
            r"(?<!\d)(401)(?!\d)",
            "鉴权失败：密钥不对或已失效（腾讯原始 HTTP {code}）",
        ),
        (
            r"(?<!\d)(429)(?!\d)",
            "请求太频繁触发流控（腾讯原始 HTTP {code}）；稍后再试",
        ),
    ),
    VENDOR_DOUBAO: (
        (
            r"(?<!\d)(403)(?!\d)",
            (
                "协议资源号或接口地址不匹配（豆包原始 HTTP {code}）："
                "确认 X-Api-Resource-Id；资源号正确后再查密钥权限"
            ),
        ),
        (
            r"(?<!\d)(401)(?!\d)",
            "鉴权失败：API Key 不对或已失效（豆包原始 HTTP {code}）",
        ),
        (
            r"(?<!\d)(429)(?!\d)",
            "请求太频繁触发流控（豆包原始 HTTP {code}）；稍后再试",
        ),
    ),
}

#: 厂商不明且消息里没有数字错误码时，才按字面类别兜底。
#: 有数字码时不能拿“资源包/欠费”这类词去猜，否则会把别家的 4004/4002 套错。
_GENERIC_WORD_RULES = (
    (
        r"未授权|未开通|unauthorized|not\s+subscribed|not\s+activated",
        (
            "服务未授权或未开通（原始信息：{code}）；"
            "这是账号/服务开通问题，不是资源包"
        ),
    ),
    (
        r"密钥[^，。\n]{0,12}(?:错误|无效|不对)|invalid\s+(?:api\s*)?key|api[\s_-]*key[^，。\n]{0,12}(?:invalid|incorrect)",
        "密钥错误或无效（原始信息：{code}）；检查密钥是否填对、是否失效",
    ),
    (
        r"insufficient\s+(?:balance|quota)|quota(?:\s+exceeded)?|额度|资源包",
        "额度不足或资源包用完（原始信息：{code}）；检查资源包余量",
    ),
    (
        r"欠费|arrears|in\s+arrears|overdue",
        "账号欠费（原始信息：{code}）；充值后再试",
    ),
    (
        r"rate\s*limit(?:\s+exceeded)?|too\s+many\s+requests|流控|限流|请求太频繁",
        "请求太频繁触发流控（原始信息：{code}）；稍后再试",
    ),
)

#: 厂商不明时的安全兜底；不认识就返回空串，让调用方保留原文。
_GENERIC_RULES = (
    (
        r"尚未接入|未接入",
        (
            "该服务在当前代码里未接入或还没有实现（原始信息：{code}）；"
            "这不是账号授权或资源包问题"
        ),
    ),
    (
        r"没有流式实现|不是[^，。；\n]{0,20}流式服务|Not\s+support|Unsupported|不支持",
        "该服务或协议在当前代码/接口里不支持（原始信息：{code}）",
    ),
    (
        r"(?<!\d)(AuthFailure)(?!\w)",
        "鉴权/签名失败（原始信息：{code}）；检查密钥、地域和签名",
    ),
    (
        r"(?<!\d)(UserHasNoAmount)(?!\w)",
        "额度不足（原始信息：{code}）；买资源包或换有额度的引擎",
    ),
    (
        r"(?<!\d)(UserNotRegistered)(?!\w)",
        "服务未开通或未授权（原始信息：{code}）；去厂商控制台开通",
    ),
    (
        r"签名过期|signature\s+expired",
        "签名已过期（原始信息：{code}）",
    ),
    (
        r"(?<!\d)(401)(?!\d)",
        "鉴权失败：密钥不对或已失效（原始 HTTP {code}）",
    ),
    (
        r"(?<!\d)(429)(?!\d)",
        "请求太频繁触发流控（原始 HTTP {code}）；稍后再试",
    ),
    (
        r"(?<!\d)(403)(?!\d)",
        (
            "HTTP 403：权限、资源号或访问限制（原始错误码 {code}）；"
            "按厂商文档确认，不能只凭 403 判定账号已开通"
        ),
    ),
)

_VENDOR_ALIASES = {
    "xunfei": VENDOR_XUNFEI,
    "讯飞": VENDOR_XUNFEI,
    "iflytek": VENDOR_XUNFEI,
    "doubao": VENDOR_DOUBAO,
    "豆包": VENDOR_DOUBAO,
    "volc": VENDOR_DOUBAO,
    "火山": VENDOR_DOUBAO,
    "tencent": VENDOR_TENCENT,
    "腾讯": VENDOR_TENCENT,
    "腾讯云": VENDOR_TENCENT,
    "tencentcloud": VENDOR_TENCENT,
}

#: 厂商原始错误码 -> 分类。只认该厂商自己的码，不跨厂商套用。
_VENDOR_CODE_KINDS = {
    VENDOR_TENCENT: {
        "4002": ERROR_CREDENTIALS,
        "4003": ERROR_UNAUTHORIZED,
        "4004": ERROR_QUOTA,
        "4005": ERROR_QUOTA,
        "4001": ERROR_PROTOCOL,
        "4006": ERROR_PROTOCOL,
        "4007": ERROR_PROTOCOL,
        "4008": ERROR_PROTOCOL,
        "4009": ERROR_PROTOCOL,
        "4010": ERROR_PROTOCOL,
        "4011": ERROR_PROTOCOL,
        "4012": ERROR_PROTOCOL,
        "4013": ERROR_PROTOCOL,
        "4014": ERROR_PROTOCOL,
        "4015": ERROR_PROTOCOL,
        "4016": ERROR_PROTOCOL,
        "4017": ERROR_PROTOCOL,
        "4018": ERROR_PROTOCOL,
        "401": ERROR_CREDENTIALS,
        "403": ERROR_UNAUTHORIZED,
    },
    VENDOR_XUNFEI: {
        "11200": ERROR_UNAUTHORIZED,
        "11201": ERROR_UNAUTHORIZED,
        "100019": ERROR_UNAUTHORIZED,
        "35001": ERROR_CREDENTIALS,
        "35030": ERROR_CREDENTIALS,
        "100002": ERROR_CREDENTIALS,
        "100020": ERROR_CREDENTIALS,
        "35002": ERROR_QUOTA,
        "10163": ERROR_PROTOCOL,
    },
    VENDOR_DOUBAO: {
        "401": ERROR_CREDENTIALS,
        "403": ERROR_PROTOCOL,
        "429": ERROR_QUOTA,
    },
}

#: 没有厂商时只认 HTTP 401/429；403 一律 unknown，不能统一算未授权。
_GENERIC_CODE_KINDS = {
    "401": ERROR_CREDENTIALS,
    "429": ERROR_QUOTA,
}


def _has_foreign_code(text: str, vendor: str) -> bool:
    """消息里出现别家已知错误码时，禁止再用字面词猜分类。"""
    for owner, codes in _VENDOR_CODE_KINDS.items():
        if owner == vendor:
            continue
        for code in codes:
            if re.search(rf"(?<!\d){re.escape(code)}(?!\d)", text):
                return True
    return False

#: 没有数字码、或厂商未覆盖时，才看原文里的明确类别词。
_GENERIC_KIND_TEXT_RULES = (
    (
        (
            r"未授权|未开通|unauthorized|not\s+subscribed|not\s+activated"
            r"|licc\s*failed"
        ),
        ERROR_UNAUTHORIZED,
    ),
    (
        (
            r"invalid\s+(?:api\s*)?key|api[\s_-]*key[^，。\n]{0,12}(?:invalid|incorrect)"
            r"|密钥[^，。\n]{0,12}(?:错误|无效|不对)|AuthFailure"
            r"|signature\s+(?:invalid|expired|error)"
            r"|签名[^，。\n]{0,12}(?:错误|无效|过期|失败|不对)"
        ),
        ERROR_CREDENTIALS,
    ),
    (
        (
            r"insufficient\s+(?:balance|quota)|quota(?:\s+exceeded)?|额度|欠费|资源包"
            r"|rate\s*limit|too\s+many\s+requests|流控|限流"
        ),
        ERROR_QUOTA,
    ),
    (
        (
            r"不支持|Not\s+support|Unsupported|参数|协议|音频数据|采样率|声道|格式|编码"
            r"|资源号|接口[^，。\n]{0,12}不匹配|尚未接入|未接入|没有流式实现"
            r"|不是[^，。；\n]{0,20}流式服务"
        ),
        ERROR_PROTOCOL,
    ),
)


#: 每个服务只在这里描述协议事实；vendor/mode/name/wired 从 SERVICES / MATRIX 派生。
#: continuous 表示持续 PCM 会话是否已接入。xf_rtasr_llm 按 M5 接入目标填 True
#:（持续会话由 asr_xunfei_stream 提供）；未接入服务一律 False，不能靠
#: transport=stream 冒充持续实现。真实会话是否在跑只看 runtime_rows()。
_PROTOCOLS = {
    # ---- 讯飞 ----
    "xf_rtasr_llm": {"transport": "stream", "continuous": True,
                     "idle_timeout": 15, "session_limit": 8 * 60 * 60,
                     "keys": ("APPID", "APIKey", "APISecret")},
    "xf_iat_llm_2": {"transport": "stream", "continuous": False,
                     "keys": ("APPID", "APIKey", "APISecret")},
    "xf_iat_llm_1": {"transport": "stream", "continuous": False,
                     "keys": ("APPID", "APIKey", "APISecret")},
    "xf_iat_llm_multi": {"transport": "stream", "continuous": False,
                         "keys": ("APPID", "APIKey", "APISecret")},
    "xf_iat_llm_dialect": {"transport": "stream", "continuous": False,
                           "keys": ("APPID", "APIKey", "APISecret")},
    "xf_iat_classic": {"transport": "ws_once", "continuous": False,
                       "endpoint": "eos", "endpoint_default_ms": 2000,
                       "endpoint_effective_ms": 2000,
                       "keys": ("APPID", "APIKey", "APISecret")},
    "xf_file_fast": {"transport": "file", "continuous": False,
                     "keys": ("APPID", "APIKey", "APISecret")},
    "xf_file_large": {"transport": "file", "continuous": False,
                      "keys": ("APPID", "APIKey", "APISecret")},
    # ---- 豆包 ----
    "db_stream": {"transport": "stream", "continuous": True,
                  "endpoint": "end_window_size", "endpoint_default_ms": 800,
                  "endpoint_effective_ms": 800,
                  "keys": ("APIKey",)},
    "db_file": {"transport": "file", "continuous": False, "keys": ("APIKey",)},
    # ---- 腾讯 ----
    #: 默认字段是模块里的协议默认（1000/30000）；effective 是 mic/desktop
    #: 两条实际调用都验证过的 600/8000，不能用一个字段抹掉两者的区别。
    "tx_stream_2": {"transport": "stream", "continuous": True,
                    "endpoint": "vad_silence_time",
                    "endpoint_default_ms": 1000,
                    "endpoint_effective_ms": 600,
                    "max_sentence": "max_speak_time",
                    "max_sentence_default_ms": 30000,
                    "max_sentence_effective_ms": 8000,
                    "keys": ("AppID", "SecretId", "SecretKey")},
    "tx_stream_1": {"transport": "stream", "continuous": True,
                    "endpoint": "vad_silence_time",
                    "endpoint_default_ms": 1000,
                    "endpoint_effective_ms": 600,
                    "max_sentence": "max_speak_time",
                    "max_sentence_default_ms": 30000,
                    "max_sentence_effective_ms": 8000,
                    "keys": ("AppID", "SecretId", "SecretKey")},
    "tx_stream_generic": {"transport": "stream", "continuous": True,
                          "endpoint": "vad_silence_time",
                          "endpoint_default_ms": 1000,
                          "endpoint_effective_ms": 600,
                          "max_sentence": "max_speak_time",
                          "max_sentence_default_ms": 30000,
                          "max_sentence_effective_ms": 8000,
                          "keys": ("AppID", "SecretId", "SecretKey")},
    #: 腾讯录音文件识别只走 SecretId/SecretKey，不需要 AppID。
    "tx_file_2": {"transport": "file", "continuous": False,
                  "keys": ("SecretId", "SecretKey")},
    "tx_file_1": {"transport": "file", "continuous": False,
                  "keys": ("SecretId", "SecretKey")},
    "tx_file_generic": {"transport": "file", "continuous": False,
                        "keys": ("SecretId", "SecretKey")},
}

_PROTOCOL_DEFAULTS = {
    "transport": "",
    "continuous": False,
    "endpoint": "",
    "endpoint_default_ms": None,
    "endpoint_effective_ms": None,
    "max_sentence": "",
    "max_sentence_default_ms": None,
    "max_sentence_effective_ms": None,
    "keys": (),
    "session_limit": None,
    "session_limit_unit": "s",
    "idle_timeout": None,
    "idle_timeout_unit": "s",
}

#: service -> (vendor, mode)，按 MATRIX 的现有顺序展开。
_SERVICE_ORDER: list[str] = []
_SERVICE_META: dict[str, tuple[str, str]] = {}
for (_vendor, _mode), _services in MATRIX.items():
    for _service in _services:
        if _service in SERVICES and _service not in _SERVICE_META:
            _SERVICE_META[_service] = (_vendor, _mode)
            _SERVICE_ORDER.append(_service)


def _build_capabilities() -> dict[str, dict]:
    built = {}
    for service in _SERVICE_ORDER:
        vendor, mode = _SERVICE_META[service]
        row = dict(_PROTOCOL_DEFAULTS)
        row.update(_PROTOCOLS.get(service, {}))
        row.update({
            "vendor": vendor,
            "mode": mode,
            "service": service,
            "name": SERVICES[service][0],
            "wired": SERVICES[service][2],
        })
        built[service] = row
    return built


_CAPABILITIES = _build_capabilities()


def capability(service: str) -> dict:
    """单个服务的完整能力：协议、代码接入、参数名和密钥名称。

    返回新字典；调用方改了不会污染矩阵。未知服务返回 safe 空能力，不抛异常。
    """
    key = str(service or "")
    if key in _CAPABILITIES:
        return dict(_CAPABILITIES[key])
    return {
        "vendor": "",
        "mode": "",
        "service": key,
        "name": key,
        "wired": False,
        "continuous": False,
        "transport": "",
        "endpoint": "",
        "endpoint_default_ms": None,
        "endpoint_effective_ms": None,
        "max_sentence": "",
        "max_sentence_default_ms": None,
        "max_sentence_effective_ms": None,
        "keys": (),
        "session_limit": None,
        "session_limit_unit": "s",
        "idle_timeout": None,
        "idle_timeout_unit": "s",
    }


def rows() -> list[dict]:
    """全部服务能力行，顺序与 MATRIX 的优先级一致。"""
    return [capability(service) for service in _SERVICE_ORDER]


def services(vendor: str, mode: str) -> list[dict]:
    """某个厂商、某种模式下的服务清单（给设置页下拉用）。"""
    items = []
    for key in MATRIX.get((vendor, mode), []):
        row = capability(key)
        item = {"key": key, "name": row["name"], "note": SERVICES[key][1],
                "wired": row["wired"]}
        item.update(row)
        items.append(item)
    return items


#: 授权状态只有 /asr/state 明确给出时才变化，默认永远是「未检测」。
AUTHORIZATION_UNDETECTED = "未检测"
AUTHORIZATION_GRANTED = "已授权"
AUTHORIZATION_DENIED = "未授权"


def _text(value) -> str:
    return str(value or "").strip()


def _mapping(value) -> dict:
    return value if isinstance(value, dict) else {}


def _number(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _authorization(table: dict, service: str) -> str:
    value = table.get(service)
    if value is None:
        return AUTHORIZATION_UNDETECTED
    if isinstance(value, bool):
        return AUTHORIZATION_GRANTED if value else AUTHORIZATION_DENIED
    text = _text(value)
    return text or AUTHORIZATION_UNDETECTED


def _runtime_row(row: dict, state: dict) -> dict:
    last = _mapping(state.get("last_route"))
    asr = _mapping(state.get("asr"))
    desktop = _mapping(state.get("desktop"))
    auth = _mapping(state.get("authorization"))

    last_service = _text(last.get("service"))
    last_vendor = _text(last.get("vendor"))
    last_mode = _text(last.get("mode"))
    last_used = bool(
        last_service == row["service"]
        and (not last_vendor or last_vendor == row["vendor"])
        and (not last_mode or last_mode == row["mode"])
    )

    #: 新 /asr/state 会直接给真实 stream_service/stream_engine；没有时退回
    #: 配置里的 asr.service（旧调用兼容）。auto 一律不猜。
    selected_service = _text(state.get("stream_service")) or _text(
        asr.get("service"))
    selected_vendor = _text(asr.get("vendor"))
    selected_mode = _text(asr.get("mode"))
    stream_active = bool(
        state.get("stream_active")
        and row["continuous"]
        and selected_service not in ("", AUTO)
        and selected_service == row["service"]
        and (not selected_vendor or selected_vendor == row["vendor"])
        and (not selected_mode or selected_mode == row["mode"])
    )
    stream_engine = _text(state.get("stream_engine")) if stream_active else ""

    desktop_service = _text(desktop.get("service"))
    desktop_vendor = _text(desktop.get("provider"))
    desktop_active = bool(
        desktop.get("active")
        and row["continuous"]
        and row["mode"] == MODE_STREAM
        and desktop_service not in ("", AUTO)
        and desktop_service == row["service"]
        and (not desktop_vendor or desktop_vendor == row["vendor"])
    )
    desktop_engine = _text(desktop.get("engine")) if desktop_active else ""

    parts = []
    if last_used:
        parts.append("last_route")
    if stream_active:
        parts.append("stream_active")
    if desktop_active:
        parts.append("desktop_active")

    merged = dict(row)
    merged["authorization"] = _authorization(auth, row["service"])
    merged["runtime"] = {
        "last_used": last_used,
        "last_used_at": _number(last.get("at")) if last_used else None,
        "engine": _text(last.get("engine")) if last_used else "",
        "stream_active": stream_active,
        "stream_engine": stream_engine,
        "desktop_active": desktop_active,
        "desktop_engine": desktop_engine,
        "source": "+".join(parts),
    }
    return merged


def runtime_rows(asr_state: dict | None = None) -> list[dict]:
    """能力行 + 真实运行状态；纯函数，不读配置/密钥/文件。

    - 授权默认「未检测」，只有 `asr_state["authorization"]` 给出该服务时才变；
      建连/运行不会反推授权；
    - `last_used` 只认 `/asr/state.last_route` 命中的那一个服务；
    - `stream_active` 优先认真实 `stream_service/stream_engine`，旧状态没有时
      才退回 `asr.service`；`auto` 且没有真实服务时不猜；
    - `desktop_active` 只认 `desktop.active` 为真且 `desktop.service` 明确；
      只有配置、没有 active 时不把配置当运行。
    """
    state = asr_state if isinstance(asr_state, dict) else {}
    return [_runtime_row(row, state) for row in rows()]


def chain(vendor: str, mode: str, service: str = AUTO) -> list[str]:
    """选中的服务解析成实际要依次尝试的链。

    service 为 auto 或空 → 整个优先级链；
    选了具体服务 → 只用它（用户明确指定，别偷偷换成别的）。
    """
    all_keys = MATRIX.get((vendor, mode), [])
    if not service or service == AUTO:
        return list(all_keys)
    return [service] if service in all_keys else list(all_keys)


def _vendor_key(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return _VENDOR_ALIASES.get(text) or _VENDOR_ALIASES.get(text.lower(), text.lower())


def _infer_vendor(text: str) -> str:
    lower = text.lower()
    for alias, vendor in (("讯飞", VENDOR_XUNFEI), ("iflytek", VENDOR_XUNFEI),
                          ("腾讯", VENDOR_TENCENT), ("tencent", VENDOR_TENCENT),
                          ("豆包", VENDOR_DOUBAO), ("doubao", VENDOR_DOUBAO),
                          ("火山", VENDOR_DOUBAO)):
        if alias in text or alias in lower:
            return vendor
    return ""


def _raw_code(text: str, match) -> str:
    """优先保留规则匹配到的码/token，不拿消息里的请求号冒充错误码。"""
    for group in match.groups():
        if group and group.isdigit():
            return group
    for code in re.findall(r"(?<!\d)\d{3,6}(?!\d)", match.re.pattern):
        if re.search(rf"(?<!\d){re.escape(code)}(?!\d)", text):
            return code
    for group in match.groups():
        if group:
            return group.strip()
    return match.group(0).strip()


def _apply_rules(rules: tuple, text: str) -> str:
    for pattern, template in rules:
        match = re.search(pattern, text, re.IGNORECASE)
        if match:
            return template.format(code=_raw_code(text, match))
    return ""


def _has_numeric_code(text: str) -> bool:
    return re.search(r"(?<!\d)\d{3,6}(?!\d)", text) is not None


def explain(message: str, vendor: str = "") -> str:
    """把厂商返回的错误翻成一句人话；认不出来就返回空串保留原文。

    同一个数字在不同厂商可能含义不同（例如 4004/4001），所以先按 vendor 查
    厂商自己的规则；只有厂商不明时才走安全兜底。消息里带数字错误码时，
    不再拿“资源包/欠费”这类字面词去猜别家的含义。每条命中都会带上原始
    错误码/token，不替用户断定「已开通」或「额度没了」。
    """
    text = str(message or "").strip()
    if not text:
        return ""
    key = _vendor_key(vendor)
    if not key:
        key = _infer_vendor(text)
    hint = _apply_rules(_VENDOR_RULES.get(key, ()), text) if key else ""
    if hint:
        return hint
    if not _has_numeric_code(text):
        hint = _apply_rules(_GENERIC_WORD_RULES, text)
        if hint:
            return hint
    return _apply_rules(_GENERIC_RULES, text)


def error_kind(message: str, vendor: str = "") -> str:
    """按厂商原始错误码/明确协议文本分类，不读 explain 的翻译结果。

    返回 ERROR_* 常量之一。厂商明确时只认该厂商自己的码；没有厂商时只认
    HTTP 401/429，403 一律 unknown，避免把豆包资源号问题和腾讯权限问题
    统一算成“未授权”。出现别家已知错误码时返回 unknown，不再用
    “额度/欠费/未开通”这类字面词猜；请求号这类非错误码不影响明确文本。
    """
    text = str(message or "").strip()
    if not text:
        return ERROR_UNKNOWN
    key = _vendor_key(vendor)
    if not key:
        key = _infer_vendor(text)

    if key:
        for code, kind in _VENDOR_CODE_KINDS.get(key, {}).items():
            if re.search(rf"(?<!\d){re.escape(code)}(?!\d)", text):
                return kind
        if _has_foreign_code(text, key):
            return ERROR_UNKNOWN
    else:
        for code, kind in _GENERIC_CODE_KINDS.items():
            if re.search(rf"(?<!\d){re.escape(code)}(?!\d)", text):
                return kind
        if _has_foreign_code(text, ""):
            return ERROR_UNKNOWN

    for pattern, kind in _GENERIC_KIND_TEXT_RULES:
        if re.search(pattern, text, re.IGNORECASE):
            return kind
    return ERROR_UNKNOWN


def label(service: str) -> str:
    """服务 key → 中文名。"""
    return SERVICES.get(service, (service, "", False))[0]


def mode_label(mode: str) -> str:
    return dict(MODES).get(mode, mode)


def vendor_label(vendor: str) -> str:
    return dict(VENDORS).get(vendor, vendor)


def summary(mode: str, vendor: str, service: str) -> str:
    """设置页/自检用的一行摘要：现在用的厂商 · 模式 · 服务。"""
    name = "自动（按优先级）" if not service or service == AUTO else label(service)
    return f"{vendor_label(vendor)} · {mode_label(mode)} · {name}"
