"""讯飞实时语音转写大模型（RTASR LLM）持续流式 + 经典听写整段协议。

RTASR LLM（持续流式）
-------------------
地址：wss://office-api-ast-dx.iflyaisol.com/ast/communicate/v1
鉴权：accessKeyId = APIKey，参数按 key 排序拼成 k=v&k=v，HMAC-SHA1(APISecret) → base64。
音频：16k / 16bit / 单声道 PCM；1280 字节正好 40ms，边推边出字。
结果：data.cn.st.type=1 中间结果，type=0 终句；data.seg_id 是句号；
      data.ls=true 表示服务端已结束这条流。
收尾：只在关流时发一次 {"end": true, "sessionId": 同一个 uuid}，不要每句都发。

经典听写（整段兜底）
-------------------
地址：wss://ws-api.xfyun.cn/v2/iat
鉴权：HMAC-SHA256 的 host/date/request-line，拼成 authorization。
音频：同样 16k PCM / 1280 字节一帧；首帧 status=0，数据帧 status=1，
      最后一帧 status=2。business 用官方 eos（默认 2000ms），不再用 vad_eos。

生命周期由 asr_stream.StreamSession 统一管理（一个线程 + 一个队列 + 一条 WS）；
本模块只实现协议钩子（另加启动前密钥校验和错误脱敏），不另起线程或队列。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import urllib.parse
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

import aiohttp

from asr_stream import StreamSession

RTASR_HOST = "office-api-ast-dx.iflyaisol.com"
RTASR_PATH = "/ast/communicate/v1"
IAT_HOST = "ws-api.xfyun.cn"
IAT_PATH = "/v2/iat"

SAMPLE_RATE = 16000
FRAME_BYTES = 1280          # 16k / 16bit / 单声道，40ms
FRAME_MS = 40
FRAME_SECONDS = FRAME_MS / 1000.0
IAT_EOS_MS = 2000           # 经典听写官方 eos 默认值
HANDSHAKE_SECONDS = 10.0    # 等 RTASR started 确认的上限
FALLBACK_READ_SECONDS = 30.0  # 整段兜底等结果的上限（不发散成无限循环）

_SECRET_QUERY = re.compile(
    r"(?i)\b(accessKeyId|api_key|api_secret|signature|authorization)=([^&\s]+)")
_URL = re.compile(r"(?i)\b(?:wss?|https?)://\S+")


def redact(message, *secrets) -> str:
    """错误文字里不能出现密钥或带签名的 URL。"""
    text = str(message or "")
    for secret in secrets:
        if secret:
            text = text.replace(str(secret), "***")
    text = _SECRET_QUERY.sub(lambda found: f"{found.group(1)}=***", text)
    return _URL.sub("***", text)


def _utc_text(value=None) -> str:
    if isinstance(value, datetime):
        moment = value if value.tzinfo else value.replace(tzinfo=UTC)
        return moment.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    if value:
        return str(value)
    return datetime.now(UTC).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def rtasr_signature(params: dict, api_secret: str) -> str:
    """按 RTASR 文档复算签名：排序后的 k=v 串做 HMAC-SHA1 再 base64。"""
    pairs = {str(key): str(value) for key, value in (params or {}).items()
             if key != "signature"}
    origin = "&".join(f"{urllib.parse.quote(key)}={urllib.parse.quote(value)}"
                      for key, value in sorted(pairs.items()))
    digest = hmac.new(str(api_secret or "").encode(), origin.encode(),
                      hashlib.sha1).digest()
    return base64.b64encode(digest).decode()


def build_rtasr_url(app_id: str, api_key: str, api_secret: str, *,
                    session_id: str | None = None, utc=None,
                    lang: str = "autodialect", samplerate: int = SAMPLE_RATE,
                    audio_encode: str = "pcm_s16le",
                    host: str = RTASR_HOST, path: str = RTASR_PATH) -> str:
    """拼带签名的 RTASR wss 地址；同一个 session_id 要留到关流时发 end。"""
    params = {
        "accessKeyId": str(api_key or "").strip(),
        "appId": str(app_id or "").strip(),
        "uuid": str(session_id or uuid.uuid4()),
        "utc": _utc_text(utc),
        "audio_encode": audio_encode,
        "lang": lang,
        "samplerate": int(samplerate),
    }
    params["signature"] = rtasr_signature(params, api_secret)
    return f"wss://{host}{path}?" + urllib.parse.urlencode(params)


def rtasr_end_frame(session_id: str) -> str:
    """关流帧。只在停止时发，且必须和建连时的 uuid 相同。"""
    return json.dumps({"end": True, "sessionId": str(session_id)},
                      ensure_ascii=False)


def pcm_frames(pcm: bytes, frame_bytes: int = FRAME_BYTES):
    """把 16k/16bit 单声道 PCM 切成 1280 字节（40ms）一帧。"""
    if frame_bytes <= 0:
        raise ValueError("frame_bytes 必须大于 0")
    data = bytes(pcm or b"")
    for offset in range(0, len(data), frame_bytes):
        yield data[offset:offset + frame_bytes]


@dataclass(frozen=True)
class RtasrEvent:
    text: str = ""
    kind: str = ""          # partial / final / error
    seg_id: int = 0
    ls: bool = False
    error: str = ""
    action: str = ""        # result / started / error / ...


@dataclass(frozen=True)
class IatEvent:
    text: str = ""
    status: int = 0
    error: str = ""


def _as_int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _cw_text(word) -> str:
    if not isinstance(word, dict):
        return ""
    return "".join(str(piece.get("w") or "")
                   for piece in word.get("cw") or []
                   if isinstance(piece, dict))


def _words_text(items) -> str:
    """RTASR 是 rt[].ws[].cw[]，经典听写是 ws[].cw[]，两种都认。"""
    pieces: list[str] = []
    for segment in items or []:
        if not isinstance(segment, dict):
            continue
        if "cw" in segment:
            pieces.append(_cw_text(segment))
        for word in segment.get("ws") or []:
            pieces.append(_cw_text(word))
    return "".join(pieces).strip()


def _loads(data):
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data).decode("utf-8", "replace")
    if isinstance(data, str):
        return json.loads(data)
    return data


def parse_rtasr_message(data, *, secrets=()) -> RtasrEvent:
    """解析 RTASR 一帧：中间结果 / type=0 终句 / error / ls。"""
    try:
        payload = _loads(data)
    except (TypeError, ValueError, UnicodeDecodeError):
        return RtasrEvent(kind="error", error="响应不是 JSON")
    if not isinstance(payload, dict):
        return RtasrEvent(kind="error", error="响应不是 JSON 对象")

    outer_action = str(payload.get("action") or "").strip().lower()
    msg_type = str(payload.get("msg_type") or "").strip().lower()
    raw_body = payload.get("data")
    if isinstance(raw_body, (bytes, bytearray, str)):
        try:
            raw_body = _loads(raw_body)
        except (TypeError, ValueError, UnicodeDecodeError):
            raw_body = {}
    body = raw_body if isinstance(raw_body, dict) else {}
    body_action = str(body.get("action") or "").strip().lower()
    # 真实云端握手的 started 在 data.action 里，外层只有 msg_type=action；
    # 外层 action 仍优先，保留现有 action=result/error 语义。
    action = outer_action or body_action
    if action == "error" or msg_type == "error":
        return RtasrEvent(kind="error", action="error",
                          error=_rtasr_error(payload, secrets))
    if payload.get("res_type") == "frc":
        detail = body.get("desc") or "功能异常"
        return RtasrEvent(kind="error", action=action or "error",
                          error=redact(f"讯飞实时转写异常：{detail}", *secrets))

    cn = body.get("cn") if isinstance(body.get("cn"), dict) else {}
    st = cn.get("st") if isinstance(cn.get("st"), dict) else {}
    code = payload.get("code")
    # 有的成功/启动帧也带 code（如 200）；只有「没有 st 结果」且不是成功码时才当错误。
    if code not in (None, 0, "0", "", 200, "200") and not st:
        return RtasrEvent(kind="error", action=action or "error",
                          error=_rtasr_error(payload, secrets))
    ls = body.get("ls") is True or payload.get("ls") is True
    if action and action != "result":
        # started/heartbeat 等未接入的启动/控制 action 不是识别结果，不能当终句。
        return RtasrEvent(action=action, seg_id=_as_int(body.get("seg_id")),
                          ls=ls)
    text = _words_text(st.get("rt"))
    raw_type = st.get("type")
    if raw_type in (None, ""):
        result_type = 0
    else:
        result_type = _as_int(raw_type, 1)
    kind = "final" if result_type == 0 else "partial"
    return RtasrEvent(text=text, kind=kind, action=action,
                      seg_id=_as_int(body.get("seg_id")), ls=ls)


def _rtasr_error(payload: dict, secrets) -> str:
    code = payload.get("code") or payload.get("status") or ""
    detail = payload.get("desc") or payload.get("message") or payload.get("error") or ""
    message = f"讯飞实时转写错误 {code}".strip()
    if detail:
        message += f"：{detail}"
    return redact(message, *secrets)


def build_iat_url(api_key: str, api_secret: str, *,
                  host: str = IAT_HOST, path: str = IAT_PATH, now=None) -> str:
    """经典听写的 HMAC-SHA256 鉴权地址；now 可传死值方便测试。"""
    if isinstance(now, datetime):
        moment = now if now.tzinfo else now.replace(tzinfo=UTC)
        date = moment.astimezone(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    elif now is not None:
        date = datetime.fromtimestamp(float(now), UTC).strftime(
            "%a, %d %b %Y %H:%M:%S GMT")
    else:
        date = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    origin = f"host: {host}\ndate: {date}\nGET {path} HTTP/1.1"
    digest = hmac.new(str(api_secret or "").encode(), origin.encode(),
                      hashlib.sha256).digest()
    authorization = (f'api_key="{api_key}", algorithm="hmac-sha256", '
                     f'headers="host date request-line", '
                     f'signature="{base64.b64encode(digest).decode()}"')
    query = urllib.parse.urlencode({
        "host": host,
        "date": date,
        "authorization": base64.b64encode(authorization.encode()).decode(),
    })
    return f"wss://{host}{path}?{query}"


def iat_first_frame(app_id: str, *, eos: int = IAT_EOS_MS,
                    language: str = "zh_cn", domain: str = "iat",
                    accent: str = "mandarin") -> dict:
    return {
        "common": {"app_id": str(app_id or "")},
        "business": {
            "language": language,
            "domain": domain,
            "accent": accent,
            "eos": int(eos),
        },
        "data": {
            "status": 0,
            "format": f"audio/L16;rate={SAMPLE_RATE}",
            "encoding": "raw",
            "audio": "",
        },
    }


def iat_audio_frame(piece: bytes, status: int) -> dict:
    return {
        "data": {
            "status": int(status),
            "format": f"audio/L16;rate={SAMPLE_RATE}",
            "encoding": "raw",
            "audio": base64.b64encode(bytes(piece or b"")).decode(),
        },
    }


def iat_frames(app_id: str, pcm: bytes, *, eos: int = IAT_EOS_MS,
               frame_bytes: int = FRAME_BYTES) -> list[dict]:
    """经典听写整段的帧序列：status 0 首帧，1 数据帧，2 结束帧。"""
    frames = [iat_first_frame(app_id, eos=eos)]
    pieces = list(pcm_frames(pcm, frame_bytes))
    if not pieces:
        frames.append(iat_audio_frame(b"", 2))
        return frames
    for piece in pieces[:-1]:
        frames.append(iat_audio_frame(piece, 1))
    frames.append(iat_audio_frame(pieces[-1], 2))
    return frames


def parse_iat_message(data, *, secrets=()) -> IatEvent:
    """解析经典听写一帧：文本 / status / error。"""
    try:
        payload = _loads(data)
    except (TypeError, ValueError, UnicodeDecodeError):
        return IatEvent(error="响应不是 JSON")
    if not isinstance(payload, dict):
        return IatEvent(error="响应不是 JSON 对象")
    code = payload.get("code")
    if code not in (None, 0, "0", ""):
        detail = payload.get("message") or payload.get("desc") or ""
        message = f"讯飞语音听写错误 {code}".strip()
        if detail:
            message += f"：{detail}"
        return IatEvent(error=redact(message, *secrets))
    body = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    result = body.get("result") if isinstance(body.get("result"), dict) else {}
    return IatEvent(text=_words_text(result.get("ws")),
                    status=_as_int(body.get("status")))


class XunfeiRtasrStream(StreamSession):
    """RTASR LLM 持续会话：只实现 StreamSession 的四个协议钩子。"""

    name = "讯飞实时转写"

    def __init__(self, app_id: str, api_key: str, api_secret: str, *,
                 lang: str = "autodialect", samplerate: int = SAMPLE_RATE,
                 session_id: str | None = None,
                 frame_seconds: float = FRAME_SECONDS,
                 handshake_timeout: float = HANDSHAKE_SECONDS,
                 on_partial=None, on_final=None, on_error=None,
                 log=print, tag: str = "麦克风"):
        self._app_id = str(app_id or "").strip()
        self._api_key = str(api_key or "").strip()
        self._api_secret = str(api_secret or "").strip()
        self._lang = lang
        self._samplerate = int(samplerate)
        self.session_id = str(session_id or uuid.uuid4())
        self.frame_seconds = float(frame_seconds)
        self.handshake_timeout = float(handshake_timeout)
        #: 跨 feed 的余数：每次都发完整 1280 字节，避免 100ms 输入块被切成 640 短帧
        self._pending = b""
        self._audio_sent = False
        self._eos_sent = False
        self._final_by_seg: dict[int, str] = {}
        self._next_send_at = 0.0

        def _safe_log(message) -> None:
            if callable(log):
                log(redact(str(message), self._api_key, self._api_secret))

        def _safe_error(error) -> None:
            if callable(on_error):
                on_error(redact(str(error), self._api_key, self._api_secret))

        super().__init__(on_partial=on_partial, on_final=on_final,
                         on_error=_safe_error if callable(on_error) else None,
                         log=_safe_log, tag=tag)

    def start(self, timeout: float = 10.0) -> None:
        missing = [name for name, value in (
            ("app_id", self._app_id), ("api_key", self._api_key),
            ("api_secret", self._api_secret)) if not value]
        if missing:
            self.stop()
            raise RuntimeError(
                f"讯飞实时转写缺密钥：需要 {' / '.join(missing)}"
                "（在设置页或 AstrBot 插件设置里填）")
        try:
            super().start(timeout)
        except Exception as error:  # noqa: BLE001 - 把 URL/密钥从错误文字里去掉
            raise RuntimeError(redact(str(error), self._api_key,
                                      self._api_secret)) from None

    async def _open(self) -> tuple[str, dict]:
        url = build_rtasr_url(
            self._app_id, self._api_key, self._api_secret,
            session_id=self.session_id, lang=self._lang,
            samplerate=self._samplerate)
        return url, {}

    def _handshake_fail(self, message: str) -> None:
        """把握手原因留给 start()：公共 _main 的 finally 会先置 ready。"""
        self._start_error = f"RuntimeError: {message}"
        raise RuntimeError(message)

    async def _handshake(self, ws) -> None:
        """必须等到服务端 action=started；TCP/WS 建连本身不算 start 成功。"""
        try:
            message = await asyncio.wait_for(
                ws.receive(), timeout=self.handshake_timeout)
        except TimeoutError:
            self._handshake_fail("讯飞实时转写握手超时：没收到 started")
        if message is None:
            self._handshake_fail("讯飞实时转写握手失败：连接已关闭")
        if message.type != aiohttp.WSMsgType.TEXT:
            self._handshake_fail("讯飞实时转写握手失败：不是文本帧")
        event = parse_rtasr_message(
            message.data, secrets=(self._api_key, self._api_secret))
        if event.error:
            self._handshake_fail(event.error)
        if event.action == "started":
            return
        self._handshake_fail(
            f"讯飞实时转写握手失败：未收到 started（收到 {event.action or '未知消息'}）")

    async def _pace(self) -> None:
        """每帧之后都等 40ms；跨 feed 也保持同一个节奏，不靠调用方喂块速度。"""
        if self.frame_seconds <= 0:
            return
        loop = asyncio.get_running_loop()
        now = loop.time()
        self._next_send_at = max(now, self._next_send_at) + self.frame_seconds
        delay = self._next_send_at - now
        if delay > 0:
            await asyncio.sleep(delay)

    async def _send_audio(self, ws, chunk: bytes) -> None:
        data = self._pending + bytes(chunk or b"")
        frames = []
        while len(data) >= FRAME_BYTES:
            frames.append(data[:FRAME_BYTES])
            data = data[FRAME_BYTES:]
        self._pending = data
        for frame in frames:
            await ws.send_bytes(frame)
            self._audio_sent = True
            await self._pace()

    async def _send_eos(self, ws) -> None:
        if self._eos_sent:
            return
        if self._pending:
            await ws.send_bytes(self._pending)
            self._pending = b""
            self._audio_sent = True
            await self._pace()
        if self._audio_sent:
            await ws.send_str(rtasr_end_frame(self.session_id))
            self._eos_sent = True

    def _emit_final_seg(self, text: str, seg_id: int = 0) -> None:
        """终句按 seg_id 去重：不同 seg 的相同文本都要回调，同 seg 重发才吞。"""
        text = str(text or "").strip()
        if not text:
            return
        key = _as_int(seg_id)
        if self._final_by_seg.get(key) == text:
            return
        self._final_by_seg[key] = text
        if callable(self._on_final):
            self._on_final(text)

    async def _handle(self, message) -> bool:
        """返回真值让公共接收循环停下：错误帧和 ls 都表示这条流到此为止。"""
        if message.type != aiohttp.WSMsgType.TEXT:
            return False
        event = parse_rtasr_message(
            message.data, secrets=(self._api_key, self._api_secret))
        if event.error:
            self._fail(event.error)
            return True
        if event.action == "started" or (event.action and event.action != "result"):
            return False
        if event.text:
            if event.kind == "final":
                self._emit_final_seg(event.text, event.seg_id)
            else:
                self._emit_partial(event.text)
        if event.ls:
            self._log(f"[{self._tag}] 讯飞实时转写：服务端结束")
            return True
        return False

    def _fail(self, message: str) -> None:
        super()._fail(redact(message, self._api_key, self._api_secret))


class UnsupportedStreamService(RuntimeError):
    """调用方选了不支持持续 PCM 流的服务。"""


def open_stream(service: str, app_id: str = "", api_key: str = "",
                api_secret: str = "", *, final=None, partial=None, error=None,
                on_final=None, on_partial=None, on_error=None, **kwargs):
    """建一个**未启动**的讯飞持续流式会话。

    只有 xf_rtasr_llm 支持持续流式；经典 IAT 只能整段识别，这里明确拒绝，
    不返回一个“看起来能流式”的假会话。回调名同时接受 final/partial/error
    和 StreamSession 的 on_final/on_partial/on_error。
    """
    name = str(service or "").strip()
    if name != "xf_rtasr_llm":
        label = name or "未指定服务"
        raise UnsupportedStreamService(
            f"{label} 不支持持续会话（持续流式）；只有 xf_rtasr_llm"
            "（实时语音转写大模型）支持持续 PCM 流。经典 IAT 只能用于整段识别。")
    return XunfeiRtasrStream(
        app_id, api_key, api_secret,
        on_final=final if final is not None else on_final,
        on_partial=partial if partial is not None else on_partial,
        on_error=error if error is not None else on_error,
        **kwargs)
