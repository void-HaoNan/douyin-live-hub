"""腾讯云实时语音识别（WebSocket，API 2.0）：PCM 边推边出字，断句交给服务端 VAD。

地址：wss://asr.cloud.tencent.com/asr/v2/<appid>?secretid=…&needvad=1&vad_silence_time=1000…
签名：除 signature 外的参数按字典序拼成
      「asr.cloud.tencent.com/asr/v2/<appid>?k=v&k=v」，再 HMAC-SHA1(secretkey) → base64。
结果：JSON 文本帧，result.slice_type 0=一句开始 / 1=中间结果 / 2=终句（稳态），
      final=1 表示整条流结束。
文档：https://www.tencentcloud.com/document/product/1118/53937
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import random
import time
import urllib.parse
import uuid

import aiohttp

from asr_stream import StreamSession

HOST = "asr.cloud.tencent.com"
#: 默认引擎：大模型 2.0 优先，没有额度会自动降级（见 open_stream）
ENGINE = "16k_zh_en_2.0"
#: 优先级：大模型 2.0 → 大模型 1.0 → 通用
TENCENT_ENGINES = ("16k_zh_en_2.0", "16k_zh_en", "8k_zh_large", "16k_zh")
#: 引擎冷却（秒）：撞到 4003 未开通 / 4004 额度 / 4005 欠费就短期不再试。
#: 4002 是鉴权失败（密钥/签名），换引擎没用，必须抛给调用方，不能记冷却。
COOL_SECONDS = 300.0
SAMPLE_RATE = 16000
#: 一包 100ms。文档建议 200ms/5 个每秒；我们按收到的块（100ms）直接发，10 个/秒，
#: 在「1 秒不超过 25 个分片」的限制内；用 40ms 会让 1 秒发 25 个、正好踩线被 4016 拒。
PACKET_BYTES = 3200
VAD_SILENCE_MS = 1000    # 服务端断句：静音超过 1 秒算一句说完
MAX_SPEAK_MS = 30000     # 一直不停口时，每 30 秒强制断一次（文档 max_speak_time）


def build_url(app_id: str, secret_id: str, secret_key: str, *, engine: str = ENGINE,
              vad_silence_ms: int = VAD_SILENCE_MS, max_speak_ms: int = MAX_SPEAK_MS,
              voice_id: str = "", timestamp: int | None = None,
              expired: int | None = None, nonce: int | None = None) -> str:
    """拼带签名的 wss 地址。时间戳/随机数可传死值，方便测试。"""
    now = int(timestamp if timestamp is not None else time.time())
    params = {
        "secretid": str(secret_id),
        "timestamp": now,
        "expired": int(expired if expired is not None else now + 3600),
        "nonce": int(nonce if nonce is not None else random.randint(1, 10 ** 9)),
        "engine_model_type": engine,
        "voice_id": voice_id or uuid.uuid4().hex[:16],
        "voice_format": 1,
        "needvad": 1,
        "vad_silence_time": int(vad_silence_ms),
        "max_speak_time": int(max_speak_ms),
    }
    origin = (f"{HOST}/asr/v2/{app_id}?"
              + "&".join(f"{key}={params[key]}" for key in sorted(params)))
    signature = base64.b64encode(
        hmac.new(str(secret_key).encode(), origin.encode(), hashlib.sha1).digest()
    ).decode()
    params["signature"] = signature
    return f"wss://{HOST}/asr/v2/{app_id}?" + urllib.parse.urlencode(params)


def parse_result(data: dict) -> tuple:
    """服务端一帧 → (文本, slice_type, 是否整条流结束, 错误说明)。"""
    if not isinstance(data, dict):
        return "", 0, False, "不是 JSON"
    code = int(data.get("code") or 0)
    if code:
        return "", 0, False, f"{code} {data.get('message') or ''}".strip()
    result = data.get("result") or {}
    return (str(result.get("voice_text_str") or "").strip(),
            int(result.get("slice_type") or 0),
            bool(data.get("final")), "")


_COOL: dict = {}

#: 可换下一个引擎的腾讯错误：未开通 / 额度 / 欠费 / 引擎不支持。
_FALLBACK_CODES = {"4003", "4004", "4005"}
_FALLBACK_WORDS = ("UserHasNoAmount", "UserNotRegistered", "Resource pack",
                   "资源包", "额度", "欠费", "Not support", "不支持")
#: 鉴权失败：密钥或签名问题，换引擎一样失败，必须让调用方看到原始原因。
_AUTH_CODES = {"4002"}
_AUTH_WORDS = ("AuthFailure", "鉴权", "签名")


def _classify_engine_failure(code, message: str) -> tuple[str, str]:
    """按腾讯厂商错误分类，返回 (category, 给调用方看的原因)。

    category: fallback = 可换下一个引擎；auth = 鉴权失败；error = 其它错误。
    4002 一律算鉴权，不能因为原文里出现“欠费”就套成额度问题。
    """
    code_text = str(code or "").strip()
    detail = str(message or "").strip()
    raw = f"{code_text} {detail}".strip()
    labels = {"4003": "服务未开通或未授权",
              "4004": "额度不足：资源包耗尽",
              "4005": "账号欠费"}

    def fallback_reason() -> str:
        label = labels.get(code_text, "引擎不可用")
        return f"{label}（腾讯原始信息：{raw}）"

    # 明确的数字错误码优先：4002 鉴权，4003/4004/4005 可换引擎。
    if code_text in _FALLBACK_CODES:
        return "fallback", fallback_reason()
    if code_text in _AUTH_CODES:
        return "auth", f"鉴权失败或签名错误（腾讯原始信息：{raw}）"
    # 不是这四个明确错误码时，才按厂商原文关键字分类。
    if any(word in detail for word in _AUTH_WORDS):
        return "auth", f"鉴权失败或签名错误（腾讯原始信息：{raw}）"
    if any(word in raw for word in _FALLBACK_WORDS):
        return "fallback", fallback_reason()
    return "error", f"腾讯流式拒绝（腾讯原始信息：{raw}）"


def open_stream(app_id: str, secret_id: str, secret_key: str, *,
                engines: tuple = TENCENT_ENGINES, **kwargs):
    """按引擎优先级挑引擎，返回**未启动**的 (session, 实际引擎)。

    4003 未开通 / 4004 额度 / 4005 欠费进冷却，换下一个引擎；
    4002 鉴权失败和其它错误直接抛出，别把鉴权问题伪装成额度问题吞掉。

    工厂不 start：`mic_listen` / `desktop_listen` 拿到会话后会自己 start 一次。
    工厂里再 start 一次会让同一条音频队列有两个消费者、两条连接。
    """
    tried = []
    for engine in engines:
        if time.time() < _COOL.get(engine, 0.0):
            continue
        tried.append(engine)
        # 4004 是握手之后才推回来的消息，start() 抓不到；
        # 先用一次握手探测确认这个引擎能用，再构造正式会话。
        if not engine_ok(app_id, secret_id, secret_key, engine):
            continue
        return (TencentStream(app_id, secret_id, secret_key, engine=engine, **kwargs),
                engine)
    raise RuntimeError(f"腾讯流式没有可用引擎：{tried}")


def engine_probe(app_id: str, secret_id: str, secret_key: str,
                 engine: str) -> tuple[bool, str]:
    """握手探测，返回 (能否使用, 不可用原因)。

    只有 4003/4004/4005 和“引擎不支持”会记冷却并返回 False；
    4002 鉴权失败和其它协议错误直接抛 RuntimeError，原因里带腾讯原始码。
    连接/握手读取失败返回 False，不记冷却（不是账号或额度结论）。
    """
    import json as _json

    import websocket as _ws

    url = build_url(app_id, secret_id, secret_key, engine=engine)
    try:
        # 不传 sslopt：保持 websocket-client 的默认 TLS 证书校验。
        conn = _ws.create_connection(url, timeout=8)
    except Exception as error:  # noqa: BLE001 - 连不上就当本次不可用
        print(f"[识别] 腾讯流式 {engine} 连接失败：{str(error)[:50]}", flush=True)
        return False, f"连接失败：{str(error)[:80]}"
    try:
        hello = _json.loads(conn.recv())
        code = hello.get("code")
        if code in (0, None):
            return True, ""
        category, reason = _classify_engine_failure(
            code, str(hello.get("message") or ""))
        if category == "fallback":
            _COOL[engine] = time.time() + COOL_SECONDS
            print(f"[识别] 腾讯流式 {engine} 不可用（{reason[:60]}），跳过 5 分钟",
                  flush=True)
            return False, reason
        print(f"[识别] 腾讯流式 {engine} 拒绝：{reason[:80]}", flush=True)
        raise RuntimeError(f"腾讯流式 {engine} {reason}")
    except RuntimeError:
        raise
    except Exception as error:  # noqa: BLE001 - 读不到握手就当本次不可用
        print(f"[识别] 腾讯流式 {engine} 握手异常：{str(error)[:50]}", flush=True)
        return False, f"握手异常：{str(error)[:80]}"
    finally:
        try:
            conn.close()
        except Exception:  # noqa: BLE001, S110 - 关连接失败没影响
            pass


def engine_ok(app_id: str, secret_id: str, secret_key: str, engine: str) -> bool:
    """握手探测：这个引擎能不能用。

    可降级的额度/未开通错误返回 False；鉴权等错误由 engine_probe 抛出。
    """
    return engine_probe(app_id, secret_id, secret_key, engine)[0]


class TencentStream(StreamSession):
    """腾讯云实时识别会话：接口和豆包那套一样（start/feed/stop）。"""

    def __init__(self, app_id: str, secret_id: str, secret_key: str, *,
                 engine: str = ENGINE, vad_silence_ms: int = VAD_SILENCE_MS,
                 max_speak_ms: int = MAX_SPEAK_MS, on_partial=None, on_final=None,
                 on_error=None, log=print, tag: str = "麦克风",
                 eos_silence: bool = False):
        super().__init__(on_partial=on_partial, on_final=on_final,
                         on_error=on_error, log=log, tag=tag)
        self.name = "腾讯云流式"
        self._app_id = str(app_id or "").strip()
        self._secret_id = str(secret_id or "").strip()
        self._secret_key = str(secret_key or "").strip()
        self._engine = engine
        self._vad_silence_ms = int(vad_silence_ms)
        self._max_speak_ms = int(max_speak_ms)
        #: 收尾是否补 1.5 秒静音。**只给麦克风用**：麦克风说一句就停，服务端 VAD 要听到
        #: 静音才判句末；电脑声音是连续音频，静音会自然出现，绝不能伪造。
        self._eos_silence = bool(eos_silence)

    def start(self, timeout: float = 10.0) -> None:
        if not (self._app_id and self._secret_id and self._secret_key):
            self._shutdown()
            raise RuntimeError("腾讯云流式缺 AppID / SecretId / SecretKey")
        super().start(timeout)

    async def _open(self) -> tuple[str, dict]:
        url = build_url(self._app_id, self._secret_id, self._secret_key,
                        engine=self._engine, vad_silence_ms=self._vad_silence_ms,
                        max_speak_ms=self._max_speak_ms)
        return url, {}

    async def _send_audio(self, ws, chunk: bytes) -> None:
        # 100ms 的块按 40ms 切开，跟文档的 1:1 实时率一致
        for index in range(0, len(chunk), PACKET_BYTES):
            await ws.send_bytes(chunk[index:index + PACKET_BYTES])

    async def _send_eos(self, ws) -> None:
        """收尾。默认**什么都不发**（把句末判断交给厂商）。

        `eos_silence=True` 时才补 1.5 秒静音——那是**麦克风**的兼容：麦克风说一句就停，
        服务端 VAD（vad_silence_time=1000ms）收不到静音就不会给终句。
        电脑声音是连续音频，静音会自然出现，绝不能伪造（用户 2026-11-12 明确要求
        「不要做任何处理，所有处理交给 ASR 厂商」）。
        """
        if not self._eos_silence:
            return
        import asyncio

        silence = b"\x00" * PACKET_BYTES
        for _ in range(int(1.5 * 1000 / 40)):
            await ws.send_bytes(silence)
            await asyncio.sleep(0.04)

    async def _handle(self, message) -> bool:
        if message.type != aiohttp.WSMsgType.TEXT:
            return False
        try:
            data = json.loads(message.data)
        except (TypeError, ValueError):
            self._fail(f"响应不是 JSON：{str(message.data)[:80]}")
            return True
        text, slice_type, final, error = parse_result(data)
        if error:
            self._fail(error)
            return True
        if slice_type == 2:
            self._emit_final(text)
        elif text:
            self._emit_partial(text)
        if final:
            self._log(f"[{self._tag}] 腾讯云流式：服务端标记整条流结束")
            return True
        return False
