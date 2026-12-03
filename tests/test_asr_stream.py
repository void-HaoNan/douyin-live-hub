"""豆包流式识别的协议解析测试（不连网）。

覆盖：帧头/长度布局、带序号的响应帧、gzip 负载、utterances 的终句/中间结果提取，
以及断句窗口、收尾帧和错误帧描述（会话生命周期见 test_stream_lifecycle.py）。
"""
import asyncio
import gzip
import json
import os
import struct
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import asr_doubao_stream as stream


def main() -> int:
    failures = []

    # 1) 音频帧：4 字节头 + 4 字节长度 + 裸 PCM
    payload = b"\x01\x02\x03"
    built = stream.frame(stream.MSG_AUDIO_ONLY, 0, stream.SERIALIZATION_NONE,
                         stream.COMPRESSION_NONE, payload)
    expected_head = bytes([0x11, 0x20, 0x00, 0x00])
    if built[:4] != expected_head:
        failures.append(f"帧头不对：{built[:4]!r}")
    if struct.unpack(">I", built[4:8])[0] != len(payload):
        failures.append("长度字段不对")
    if built[8:] != payload:
        failures.append("负载不对")

    # 2) 普通响应帧（无序号）：flags=0，长度紧跟头
    body = json.dumps({"result": {"text": "你好"}, "sequence": 1}).encode()
    raw = stream.frame(stream.MSG_FULL_SERVER_RESPONSE, 0, stream.SERIALIZATION_JSON,
                       stream.COMPRESSION_NONE, body)
    msg_type, flags, seq, data = stream.parse_frame(raw)
    if msg_type != stream.MSG_FULL_SERVER_RESPONSE or flags != 0 or seq is not None:
        failures.append(f"无序号帧解析不对：{msg_type} {flags} {seq}")
    if (data or {}).get("result", {}).get("text") != "你好":
        failures.append(f"无序号帧内容不对：{data}")

    # 3) 带序号帧（flags=1）：长度字段在序号之后，算错会把长度读成垃圾
    with_seq = (struct.pack("BBBB", 0x11, (stream.MSG_FULL_SERVER_RESPONSE << 4) | 1, 0x10, 0)
                + struct.pack(">i", 7) + struct.pack(">I", len(body)) + body)
    msg_type, flags, seq, data = stream.parse_frame(with_seq)
    if seq != 7 or (data or {}).get("result", {}).get("text") != "你好":
        failures.append(f"带序号帧解析不对：seq={seq} data={data}")

    # 4) gzip 负载
    gz = stream.frame(stream.MSG_FULL_SERVER_RESPONSE, 0, stream.SERIALIZATION_JSON,
                      stream.COMPRESSION_GZIP, gzip.compress(body))
    _, _, _, data = stream.parse_frame(gz)
    if (data or {}).get("result", {}).get("text") != "你好":
        failures.append(f"gzip 负载没解开：{data}")

    # 5) utterances：终句/中间结果都在
    payload = {"result": {"utterances": [
        {"text": "今天天气", "definite": False},
        {"text": "今天天气不错。", "definite": True},
        {"text": "", "definite": True},
    ]}}
    got = stream.utterances(payload)
    if got != [("今天天气", False), ("今天天气不错。", True)]:
        failures.append(f"utterances 提取不对：{got}")

    # 6) 只有 result.text 时当中间结果
    got = stream.utterances({"result": {"text": "测试", "utterances": []}})
    if got != [("测试", False)]:
        failures.append(f"result.text 兜底不对：{got}")

    # 7) 断句窗口：end_window_size 必须真的进请求（2026-11-08 实测 800ms 出终句）
    if stream.URL != "wss://openspeech.bytedance.com/api/v3/sauc/bigmodel":
        failures.append(f"豆包 URL 被改了：{stream.URL}")
    if stream.RESOURCE != "volc.seedasr.sauc.duration":
        failures.append(f"豆包资源号被改了：{stream.RESOURCE}")
    request = stream.StreamRecognizer("fake-key")._request()
    if request["request"].get("end_window_size") != 800:
        failures.append(f"默认断句窗口应为 800，实际 {request['request'].get('end_window_size')}")
    custom = stream.StreamRecognizer("fake-key", end_window_size=1200)
    if custom._request()["request"].get("end_window_size") != 1200:
        failures.append("自定义断句窗口没进请求")
    try:
        stream.StreamRecognizer("").start()
    except RuntimeError:
        pass
    else:
        failures.append("豆包缺 API Key 时 start 没有抛错")

    # 8) 收尾帧：空负载 + MSG_AUDIO_ONLY + FLAG_LAST_PACKET（协议不能变）
    class _FakeWs:
        def __init__(self):
            self.sent = []

        async def send_bytes(self, data):
            self.sent.append(data)

    async def _eos():
        ws = _FakeWs()
        await stream.StreamRecognizer("fake-key")._send_eos(ws)
        return ws.sent

    sent = asyncio.run(_eos())
    if len(sent) != 1:
        failures.append(f"豆包收尾应只发 1 帧，实际 {len(sent)}")
    else:
        msg_type, flags, _seq, data = stream.parse_frame(sent[0])
        if (msg_type, flags, data) != (stream.MSG_AUDIO_ONLY, stream.FLAG_LAST_PACKET, None):
            failures.append(f"收尾帧不对：{msg_type} {flags} {data!r}")

    # 9) 错误帧描述：JSON 优先，解不出来再退回原文（日志不能只剩「报错：None」）
    if stream.describe_error(b"", {"error": "额度不足"}) != "error=额度不足":
        failures.append("已解析的错误 JSON 没被优先使用")
    raw = stream.frame(stream.MSG_ERROR, 0, stream.SERIALIZATION_NONE,
                       stream.COMPRESSION_NONE, "爆了".encode())
    if "爆了" not in stream.describe_error(raw, None):
        failures.append("错误帧原文没进描述（会变成「报错：None」）")

    # 10) 真实错误帧：flags=0，但 raw[4:8] 是序号，raw[8:12] 才是长度，正文以 { 开头
    #     线上 hex 前缀：11f0100002aea591000000997b226572
    def _error_body(size: int) -> bytes:
        head = '{"error":"Timeout waiting next packet","pad":"'
        tail = '"}'
        return (head + "x" * (size - len(head) - len(tail)) + tail).encode()

    real_raw = bytes.fromhex("11f0100002aea59100000099") + _error_body(0x99)
    if real_raw[:16].hex() != "11f0100002aea591000000997b226572":
        failures.append(f"真实错误帧前缀没对齐：{real_raw[:16].hex()}")
    msg_type, flags, seq, data = stream.parse_frame(real_raw)
    if (msg_type, flags) != (stream.MSG_ERROR, 0):
        failures.append(f"真实错误帧头解析不对：type={msg_type} flags={flags}")
    if seq != 0x02AEA591:
        failures.append(f"真实错误帧没认出序号：{seq!r}")
    if not isinstance(data, dict) or data.get("error") != "Timeout waiting next packet":
        failures.append(f"真实错误帧正文没解析出来：{data!r}")
    hinted = stream.describe_error(real_raw, data)
    if "Timeout waiting next packet" not in hinted or not hinted.startswith("error="):
        failures.append(f"真实错误帧描述不对：{hinted!r}")
    plain = stream.describe_error(real_raw, None)
    if "Timeout waiting next packet" not in plain:
        failures.append(f"真实错误帧原文没进描述：{plain!r}")
    if "\x00" in plain or "\ufffd" in plain or "00000099" in plain:
        failures.append(f"错误帧描述把序号/长度当正文：{plain[:80]!r}")

    # 11) 兜底：flags 声明带序号，但实际长度在 raw[4:8]（按精确长度选 4 字节布局）
    body = json.dumps({"error": "fallback"}).encode()
    fallback_raw = (struct.pack("BBBB", 0x11,
                                (stream.MSG_ERROR << 4) | stream.FLAG_POSITIVE_SEQUENCE,
                                0x10, 0)
                    + struct.pack(">I", len(body)) + body)
    msg_type, flags, seq, data = stream.parse_frame(fallback_raw)
    if (msg_type, flags, seq, data) != (stream.MSG_ERROR, 1, None, {"error": "fallback"}):
        failures.append(f"带序号 flags 的兜底解析不对：{msg_type} {flags} {seq} {data!r}")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"流式协议测试：{len(failures)} 项失败")
        return 1
    print("流式协议测试：11 项全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
