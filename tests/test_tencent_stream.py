"""腾讯云流式识别的协议测试（不连网）：签名串、URL 参数、结果解析。

签名没法离线验「服务端会认」，但可以验「拼给服务端的签名串和算法自洽」：
把 URL 里的参数取出来按文档重拼一遍，HMAC-SHA1 结果必须等于 signature。
另守静音/最长一句参数、eos_silence 收尾、默认 TLS，以及握手错误的
4002 鉴权 / 4003 未开通 / 4004 额度 / 4005 欠费分类
（会话生命周期见 test_stream_lifecycle.py）。
"""
import asyncio
import base64
import hashlib
import hmac
import json
import os
import sys
import types
import urllib.parse

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import asr_tencent_stream as tencent

APPID = "1250000000"
SECRET_ID = "AKIDtesttesttesttest"
SECRET_KEY = "SECRETtesttesttest"


def main() -> int:
    failures = []

    # 1) URL 形态与必填参数
    url = tencent.build_url(APPID, SECRET_ID, SECRET_KEY, voice_id="0123456789abcdef",
                            timestamp=1700000000, expired=1700003600, nonce=12345)
    if not url.startswith(f"wss://asr.cloud.tencent.com/asr/v2/{APPID}?"):
        failures.append(f"URL 前缀不对：{url[:80]}")
    query = {key: values[0] for key, values in
             urllib.parse.parse_qs(urllib.parse.urlparse(url).query).items()}
    # 默认引擎是大模型 2.0；没额度时由 open_stream 逐级降级（另测）
    if tencent.ENGINE != "16k_zh_en_2.0":
        failures.append(f"默认引擎应为大模型2.0，实际 {tencent.ENGINE}")
    if tencent.TENCENT_ENGINES[:3] != ("16k_zh_en_2.0", "16k_zh_en", "8k_zh_large"):
        failures.append(f"引擎优先级不对：{tencent.TENCENT_ENGINES}")
    for key, want in (("needvad", "1"), ("engine_model_type", tencent.ENGINE),
                      ("voice_format", "1"), ("vad_silence_time", "1000"),
                      ("max_speak_time", "30000"), ("voice_id", "0123456789abcdef")):
        if query.get(key) != want:
            failures.append(f"参数 {key} 应为 {want}，实际 {query.get(key)}")

    # 2) 签名自洽：按文档重拼原文再算一遍 HMAC-SHA1，必须等于 URL 里的 signature
    signature = query.get("signature") or ""
    params = {key: value for key, value in query.items() if key != "signature"}
    origin = (f"asr.cloud.tencent.com/asr/v2/{APPID}?"
              + "&".join(f"{key}={params[key]}" for key in sorted(params)))
    expected = base64.b64encode(
        hmac.new(SECRET_KEY.encode(), origin.encode(), hashlib.sha1).digest()).decode()
    if signature != expected:
        failures.append("签名与「参数排序 + HMAC-SHA1」对不上")

    # 3) 换一个 secret 签名必须变（防止签名被写死）
    other = tencent.build_url(APPID, SECRET_ID, "另一个密钥", voice_id="0123456789abcdef",
                              timestamp=1700000000, expired=1700003600, nonce=12345)
    other_sig = urllib.parse.parse_qs(urllib.parse.urlparse(other).query)["signature"][0]
    if other_sig == signature:
        failures.append("换密钥签名没变，签名可能是写死的")

    # 4) 结果解析：终句 / 中间结果 / 错误 / 非 JSON
    text, slice_type, final, error = tencent.parse_result(
        {"code": 0, "result": {"slice_type": 2, "voice_text_str": "今天天气不错。"}, "final": 0})
    if (text, slice_type, final, error) != ("今天天气不错。", 2, False, ""):
        failures.append(f"终句解析不对：{(text, slice_type, final, error)}")
    text, slice_type, _, _ = tencent.parse_result(
        {"code": 0, "result": {"slice_type": 1, "voice_text_str": "今天天气"}})
    if (text, slice_type) != ("今天天气", 1):
        failures.append("中间结果解析不对")
    _, _, _, error = tencent.parse_result({"code": 4001, "message": "签名过期"})
    if "4001" not in error or "签名过期" not in error:
        failures.append(f"错误码没带出来：{error}")
    _, _, _, error = tencent.parse_result("不是字典")
    if not error:
        failures.append("非 JSON 没报错")

    # 5) 凭据不全时 start 要直接抛错（别去连网）
    try:
        tencent.TencentStream("", "", "").start()
    except RuntimeError:
        pass
    else:
        failures.append("缺凭据时 start 没有抛错")

    # 6) 静音断句 / 最长一句：构造参数必须原样保留并进 URL（600/8000 是实测口径）
    session = tencent.TencentStream(APPID, SECRET_ID, SECRET_KEY,
                                    vad_silence_ms=600, max_speak_ms=8000)
    if (session._vad_silence_ms, session._max_speak_ms) != (600, 8000):
        failures.append("腾讯会话没保留静音/最长一句参数："
                        f"{session._vad_silence_ms}/{session._max_speak_ms}")
    custom = tencent.build_url(APPID, SECRET_ID, SECRET_KEY, vad_silence_ms=600,
                               max_speak_ms=8000, voice_id="0123456789abcdef",
                               timestamp=1700000000, expired=1700003600, nonce=12345)
    custom_query = {key: values[0] for key, values in
                    urllib.parse.parse_qs(urllib.parse.urlparse(custom).query).items()}
    if custom_query.get("vad_silence_time") != "600":
        failures.append(f"静音断句参数没进 URL：{custom_query.get('vad_silence_time')}")
    if custom_query.get("max_speak_time") != "8000":
        failures.append(f"最长一句参数没进 URL：{custom_query.get('max_speak_time')}")

    # 7) 收尾：默认什么都不发；eos_silence=True 才补 1.5 秒静音（只给麦克风链路）
    class _FakeWs:
        def __init__(self):
            self.frames = []

        async def send_bytes(self, data):
            self.frames.append(data)

    default_ws = _FakeWs()
    asyncio.run(tencent.TencentStream(APPID, SECRET_ID, SECRET_KEY)._send_eos(default_ws))
    if default_ws.frames:
        failures.append(f"默认收尾不该补静音，实际发了 {len(default_ws.frames)} 帧")

    silent_ws = _FakeWs()
    real_sleep = asyncio.sleep
    asyncio.sleep = lambda _seconds: real_sleep(0)
    try:
        asyncio.run(tencent.TencentStream(APPID, SECRET_ID, SECRET_KEY,
                                          eos_silence=True)._send_eos(silent_ws))
    finally:
        asyncio.sleep = real_sleep
    want_frames = int(1.5 * 1000 / 40)
    if len(silent_ws.frames) != want_frames:
        failures.append(f"eos_silence 应发 {want_frames} 帧，实际 {len(silent_ws.frames)}")
    if any(frame != b"\x00" * tencent.PACKET_BYTES for frame in silent_ws.frames):
        failures.append("eos_silence 的帧不是 3200 字节静音")

    # 8) final=1 表示整条流结束（会话据此退出，不再等音频）
    _, _, final, _ = tencent.parse_result(
        {"code": 0, "result": {"slice_type": 2, "voice_text_str": "完了。"}, "final": 1})
    if not final:
        failures.append("final=1 没解析成整条流结束")

    # 以下用假 WebSocket 模块，不连网、不读密钥。
    connection_options: list[dict] = []

    class _FakeSocket:
        def __init__(self, payload):
            self._payload = json.dumps(payload, ensure_ascii=False)

        def recv(self):
            return self._payload

        def close(self):
            pass

    def with_fake_ws(payload, func):
        connection_options.clear()
        fake_ws = types.ModuleType("websocket")

        def create_connection(_url, **kwargs):
            connection_options.append(dict(kwargs))
            return _FakeSocket(payload)

        fake_ws.create_connection = create_connection
        previous = sys.modules.get("websocket")
        sys.modules["websocket"] = fake_ws
        tencent._COOL.clear()
        try:
            return func()
        finally:
            if previous is None:
                sys.modules.pop("websocket", None)
            else:
                sys.modules["websocket"] = previous

    # 9) 握手必须走默认 TLS：不得用 cert_reqs=0 关掉证书校验
    try:
        probe_ok = with_fake_ws(
            {"code": 0},
            lambda: tencent.engine_ok(APPID, SECRET_ID, SECRET_KEY, tencent.ENGINE))
    except Exception as error:  # noqa: BLE001 - 失败要收进报告
        failures.append(f"正常握手探测不该抛异常：{error}")
        probe_ok = False
    if not probe_ok:
        failures.append("code=0 的握手没被判为可用")
    if connection_options and "sslopt" in connection_options[-1]:
        failures.append(f"engine_ok 仍在改 TLS 校验：{connection_options[-1]['sslopt']}")

    # 10) 4002 是鉴权失败：必须原样抛给调用方，不能进额度冷却
    try:
        with_fake_ws(
            {"code": 4002, "message": "鉴权失败：签名错误"},
            lambda: tencent.engine_ok(APPID, SECRET_ID, SECRET_KEY, tencent.ENGINE))
    except RuntimeError as error:
        if "4002" not in str(error) or "鉴权" not in str(error):
            failures.append(f"4002 抛出的原因不准确：{error}")
    else:
        failures.append("4002 鉴权失败被静默吞掉（应抛给调用方）")
    if tencent.ENGINE in tencent._COOL:
        failures.append("4002 鉴权失败被误记成额度冷却")

    # 11) 4003 未开通 / 4004 额度 / 4005 欠费才是可降级、可冷却的引擎不可用
    for code, message in ((4003, "AppID 服务未开通"), (4004, "资源包耗尽"),
                          (4005, "账号欠费")):
        try:
            ok = with_fake_ws(
                {"code": code, "message": message},
                lambda: tencent.engine_ok(APPID, SECRET_ID, SECRET_KEY, tencent.ENGINE))
        except Exception as error:  # noqa: BLE001 - 可降级错误不该抛
            failures.append(f"{code} 应判为引擎不可用并继续降级，实际抛错：{error}")
            continue
        if ok:
            failures.append(f"{code} 被误判为引擎可用")
        if tencent.ENGINE not in tencent._COOL:
            failures.append(f"{code} 没有进入引擎冷却，后续不会自动降级")

    # 12) open_stream 遇 4002 必须让调用方看到鉴权原因，不能换成“没有可用引擎”
    try:
        with_fake_ws(
            {"code": 4002, "message": "鉴权失败：签名错误"},
            lambda: tencent.open_stream(
                APPID, SECRET_ID, SECRET_KEY,
                engines=(tencent.ENGINE, tencent.TENCENT_ENGINES[1])))
    except RuntimeError as error:
        if "4002" not in str(error) or "鉴权" not in str(error):
            failures.append(f"open_stream 没把 4002 鉴权原因带出来：{error}")
    else:
        failures.append("open_stream 在 4002 时没有抛错")
    if len(connection_options) != 1:
        failures.append(f"4002 不该继续探测其它引擎，实际探测 {len(connection_options)} 个")

    for line in failures:
        print("  [失败]", line)
    if failures:
        print(f"腾讯云流式测试：{len(failures)} 项失败")
        return 1
    print("腾讯云流式测试：12 组全部通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
