"""豆包（火山引擎）大模型流式语音识别：麦克风 PCM 边推边出字，断句交给服务端。

协议（实测 2026-11-08）：
  wss://openspeech.bytedance.com/api/v3/sauc/bigmodel
  鉴权：X-Api-Key + X-Api-Resource-Id: volc.seedasr.sauc.duration（2.0，按时长计费）
  帧：4 字节头（版本/消息类型/序列化/压缩）+ 4 字节长度 + payload
  请求帧：JSON + gzip；音频帧：裸 PCM（16k / 16bit / 单声道），100ms 一包
  断句：响应里 utterances[].definite == true 就是「这一句说完了」，不用发结束帧也会出

和「录音文件识别」的区别：不用等一段音频凑齐，边说话边出中间结果；实测人声结束后
0.31 秒就给终句（end_window_size=800），比整段上传 + 轮询快一截。

生命周期走 asr_stream.StreamSession（start/feed/stop/closed 只有一份实现）；
这里只实现豆包的连接头、请求帧、音频帧和响应解析，断句窗口仍用 end_window_size。
计费是按时长，所以调用方要在没人说话时把会话关掉（见 mic_listen 的电平门限）。
"""
from __future__ import annotations

import gzip
import json
import struct
import uuid

import aiohttp

from asr_stream import StreamSession

URL = "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel"
RESOURCE = "volc.seedasr.sauc.duration"
SAMPLE_RATE = 16000

# 协议常量
_PROTOCOL_VERSION = 0b0001
_HEADER_SIZE_CODE = 0b0001
MSG_FULL_CLIENT_REQUEST = 0b0001
MSG_AUDIO_ONLY = 0b0010
MSG_FULL_SERVER_RESPONSE = 0b1001
MSG_ERROR = 0b1111
FLAG_NO_SEQUENCE = 0b0000
FLAG_POSITIVE_SEQUENCE = 0b0001
FLAG_LAST_PACKET = 0b0010
FLAG_LAST_NEGATIVE = 0b0011
SERIALIZATION_NONE = 0b0000
SERIALIZATION_JSON = 0b0001
COMPRESSION_NONE = 0b0000
COMPRESSION_GZIP = 0b0001


def frame(msg_type: int, flags: int, serialization: int, compression: int,
          payload: bytes = b"") -> bytes:
    """拼一帧：4 字节头 + 4 字节长度 + payload。"""
    header = struct.pack("BBBB", (_PROTOCOL_VERSION << 4) | _HEADER_SIZE_CODE,
                         (msg_type << 4) | flags,
                         (serialization << 4) | compression, 0)
    return header + struct.pack(">I", len(payload)) + payload


def _layout(raw: bytes) -> tuple:
    """定位帧载荷，返回 (载荷起点, 序号, 长度, 压缩标志)。

    豆包线上出现过 flags=0 但确实带序号的错误帧（2026-11-17 实测前缀
    11f0100002aea59100000099）：raw[4:8] 是序号、raw[8:12] 才是长度。
    不能只看 flags 猜布局，规则是：
    1. 长度字段必须和「剩余字节数」精确相等才算命中；
    2. 带序号 flags（1/3）优先 8 字节布局，否则优先 4 字节布局；
    3. 另一个位置作为有校验的兜底；两个都不精确时保持 flags 对应的旧布局（截断负载）。
    """
    if len(raw) < 8:
        return 4, None, 0, COMPRESSION_NONE
    flags = raw[1] & 0x0F
    compression = raw[2] & 0x0F
    prefer_sequence = flags in (FLAG_POSITIVE_SEQUENCE, FLAG_LAST_NEGATIVE)
    order = (8, 4) if prefer_sequence else (4, 8)
    for offset in order:
        if len(raw) < offset + 4:
            continue
        size = struct.unpack(">I", raw[offset:offset + 4])[0]
        if size == len(raw) - offset - 4:
            sequence = (struct.unpack(">i", raw[4:8])[0]
                        if offset == 8 else None)
            return offset, sequence, size, compression
    offset = order[0]
    if len(raw) < offset + 4:
        offset = 4
    sequence = struct.unpack(">i", raw[4:8])[0] if offset == 8 else None
    size = (struct.unpack(">I", raw[offset:offset + 4])[0]
            if len(raw) >= offset + 4 else 0)
    return offset, sequence, size, compression


def parse_frame(raw: bytes) -> tuple:
    """拆一帧，返回 (消息类型, 标志, 序号, JSON 数据或 None)。

    长度字段与剩余字节精确匹配决定有没有序号：正常帧（flags 0/2）长度在 4 字节处，
    带序号帧（flags 1/3）在 8 字节处；另一个位置只作为有校验的兜底。
    """
    if len(raw) < 8:
        return 0, 0, None, None
    header = raw[:4]
    msg_type = (header[1] >> 4) & 0x0F
    flags = header[1] & 0x0F
    serialization = (header[2] >> 4) & 0x0F
    offset, sequence, size, compression = _layout(raw)
    payload = raw[offset + 4: offset + 4 + size]
    if compression == COMPRESSION_GZIP and payload:
        payload = gzip.decompress(payload)
    data = None
    if serialization == SERIALIZATION_JSON and payload:
        try:
            data = json.loads(payload.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            data = None
    return msg_type, flags, sequence, data


def utterances(payload: dict) -> list:
    """从一帧响应里取 (文本, 是否终句)，中间结果和终句都在里面。"""
    result = (payload or {}).get("result") or {}
    found = []
    for item in result.get("utterances") or []:
        text = str(item.get("text") or "").strip()
        if text:
            found.append((text, bool(item.get("definite"))))
    if not found:
        text = str(result.get("text") or "").strip()
        if text:
            found.append((text, False))
    return found


def describe_error(raw: bytes, parsed) -> str:
    """把服务端的错误帧变成一句话。

    以前这里直接 str(data)，而错误帧的 payload 解析不出来时 data 是 None，
    日志就只剩「报错：None」，根本没法排查（2026-11-12 用户贴日志就是这个）。
    现在先用和 parse_frame 相同的长度校验定位载荷（不再把序号/长度当正文），
    再依次尝试：已解析的 JSON → gzip 解压 → UTF-8 原文 → 十六进制前 60 字节。
    """
    if isinstance(parsed, dict):
        for key in ("error", "message", "code"):
            if parsed.get(key):
                return f"{key}={str(parsed[key])[:160]}"
        return str(parsed)[:200]
    offset, _sequence, size, compression = _layout(raw)
    payload = raw[offset + 4: offset + 4 + size] if len(raw) >= offset + 4 else b""
    if not payload:
        return f"未知错误帧（{len(raw)} 字节）"
    if compression == COMPRESSION_GZIP:
        try:
            body = gzip.decompress(payload).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001 - 压缩帧解不开就退回十六进制
            return payload[:60].hex()
        return body.strip()[:200] if body.strip() else payload[:60].hex()
    body = payload.decode("utf-8", "replace")
    if body.strip():
        return body.strip()[:200]
    return payload[:60].hex()


class StreamRecognizer(StreamSession):
    """一个流式会话：start() 建连，feed() 推 PCM，stop() 收尾。

    回调在识别线程里跑，别在回调里做重活；mic_listen 只往队列里塞事件。
    连接失败在 start() 里抛异常，调用方据此回退到 VAD + 整段识别。
    """

    def __init__(self, api_key: str, *, url: str = URL, resource: str = RESOURCE,
                 end_window_size: int = 800, on_partial=None, on_final=None,
                 on_error=None, log=print, tag: str = "麦克风"):
        super().__init__(on_partial=on_partial, on_final=on_final, on_error=on_error,
                         log=log, tag=tag)
        self.name = "豆包流式识别"
        self._api_key = str(api_key or "").strip()
        self._url = url
        self._resource = resource
        self._end_window_size = int(end_window_size)

    def start(self, timeout: float = 10.0) -> None:
        if not self._api_key:
            self._shutdown()
            raise RuntimeError("没有豆包 API Key")
        super().start(timeout)

    # ---- 协议钩子 ----
    def _request(self) -> dict:
        return {
            "user": {"uid": "douyin-live-hub"},
            "audio": {"format": "pcm", "rate": SAMPLE_RATE, "bits": 16, "channel": 1},
            "request": {
                "model_name": "bigmodel",
                "enable_itn": True,
                "enable_punc": True,
                "show_utterances": True,
                "result_type": "single",
                "end_window_size": self._end_window_size,
            },
        }

    async def _open(self) -> tuple[str, dict]:
        headers = {
            "X-Api-Key": self._api_key,
            "X-Api-Resource-Id": self._resource,
            "X-Api-Request-Id": str(uuid.uuid4()),
            "X-Api-Sequence": "-1",
        }
        return self._url, headers

    async def _handshake(self, ws) -> None:
        body = gzip.compress(json.dumps(self._request()).encode("utf-8"))
        await ws.send_bytes(frame(MSG_FULL_CLIENT_REQUEST, FLAG_NO_SEQUENCE,
                                  SERIALIZATION_JSON, COMPRESSION_GZIP, body))
        first = await ws.receive(timeout=10)
        if first.type != aiohttp.WSMsgType.BINARY:
            # TEXT/CLOSE 不是豆包的握手成功响应；以前安静放过，start() 会假装连上
            kind = getattr(first.type, "name", str(first.type))
            detail = str(getattr(first, "data", ""))[:120]
            raise RuntimeError(f"豆包握手收到 {kind} 帧，不是二进制响应：{detail}")
        msg_type, _flags, _seq, hello = parse_frame(first.data)
        if msg_type == MSG_ERROR:
            raise RuntimeError(f"豆包拒绝：{describe_error(first.data, hello)}")
        if hello and hello.get("error"):
            raise RuntimeError(f"豆包拒绝：{str(hello['error'])[:120]}")

    async def _send_audio(self, ws, chunk: bytes) -> None:
        await ws.send_bytes(frame(MSG_AUDIO_ONLY, FLAG_NO_SEQUENCE,
                                  SERIALIZATION_NONE, COMPRESSION_NONE, chunk))

    async def _send_eos(self, ws) -> None:
        await ws.send_bytes(frame(MSG_AUDIO_ONLY, FLAG_LAST_PACKET,
                                  SERIALIZATION_NONE, COMPRESSION_NONE))

    async def _handle(self, message) -> bool:
        if message.type != aiohttp.WSMsgType.BINARY:
            return False
        msg_type, _flags, _seq, data = parse_frame(message.data)
        if msg_type == MSG_ERROR:
            detail = describe_error(message.data, data)
            self._log(f"[{self._tag}] 服务端报错：{detail}")
            self._notify_error(RuntimeError(detail))
            return True
        if msg_type != MSG_FULL_SERVER_RESPONSE or not data:
            return False
        for text, definite in utterances(data):
            if definite:
                self._emit_final(text)
            else:
                self._emit_partial(text)
        return False
