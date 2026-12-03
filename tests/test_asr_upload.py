"""语音识别整段路由与腾讯错误分类测试（不联网、不读真实配置/密钥）。

真打接口的验证走联调；这里只保证：
- 提供商清单只挑 speech_to_text，**缺 api_key 的也要列出来**（2026-11-10 现场：腾讯/豆包/讯飞
  的密钥在插件设置里，条目本来就没 api_key，旧逻辑把它们全过滤掉，下拉空了、识别器也建不起来）
- 禁用的、非 STT 的条目不进清单；清单只用假配置和假密钥来源
- 小米走 chat/completions，其余走 /audio/transcriptions
- WAV 封装是 16k 单声道
- 腾讯 4002 鉴权原样抛出，4003/4004/4005 才降级冷却
- 腾讯文件识别只要求 SecretId/SecretKey，缺 AppID 只挡流式
"""
import io
import os
import sys
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from lib import llm_pick

FAKE_CONFIG = {
    "provider": [
        # AstrBot 里也有豆包：不该和内建的那条重复
        {"id": "doubao_asr", "type": "doubao_asr_file",
         "provider_type": "speech_to_text", "enable": True},
        # AstrBot 里多出来的其它 STT：追加到内建四家后面
        {"id": "glm_asr", "type": "openai_stt", "provider_type": "speech_to_text",
         "enable": True, "api_base": "https://api.example.com/v1", "model": "glm-asr"},
        # 禁用的：不列
        {"id": "off_asr", "type": "x_stt", "provider_type": "speech_to_text",
         "enable": False},
        # 不是 STT：不列
        {"id": "chat_one", "type": "openai", "provider_type": "chat_completion",
         "modalities": ["text"]},
    ]
}

BUILTIN_IDS = ["mimo_stt", "doubao_asr", "tencent_asr", "xunfei_asr"]


def check_shape(rows: list[dict]) -> None:
    for row in rows:
        assert row["id"] and row["type"] and row["model"], row


def case_tencent_error_classification() -> list[str]:
    """4002 鉴权必须抛给调用方；4003/4004/4005 才允许降级并冷却。"""
    import asr_upload

    failures: list[str] = []
    real_call = asr_upload._tencent_call
    engines = asr_upload.TENCENT_ENGINES

    def raising(message: str):
        def _raise():
            raise RuntimeError(message)
        return _raise

    def run_with(behaviors: dict) -> tuple[str, Exception | None, list[str]]:
        calls: list[str] = []

        def fake(engine, _secret_id, _secret_key, _wav):
            calls.append(engine)
            action = behaviors.get(engine)
            return action() if callable(action) else action

        asr_upload._tencent_call = fake
        asr_upload._TENCENT_COOL.clear()
        try:
            return asr_upload._recognize_tencent(
                {"key": "sid", "key2": "skey"}, b"pcm"), None, calls
        except RuntimeError as error:
            return "", error, calls

    try:
        text, error, calls = run_with({
            engines[0]: raising("腾讯云识别失败：FailedOperation.UserHasNoAmount 资源包耗尽"),
            engines[1]: "额度降级后的结果",
        })
        if error is not None or text != "额度降级后的结果":
            failures.append(f"4004 额度应降级到下一个引擎：{text!r} / {error}")
        if calls[:2] != list(engines[:2]):
            failures.append(f"4004 降级顺序不对：{calls}")
        if engines[0] not in asr_upload._TENCENT_COOL:
            failures.append("4004 额度没有进入引擎冷却")

        text, error, calls = run_with({
            engine: raising("腾讯云识别失败：AuthFailure 4002 鉴权失败")
            for engine in engines
        })
        if error is None or "4002" not in str(error) or "鉴权" not in str(error):
            failures.append(f"4002 鉴权没有原样抛给调用方：{error}")
        if calls != [engines[0]]:
            failures.append(f"4002 鉴权不该继续换引擎，实际尝试：{calls}")
        if any(engine in asr_upload._TENCENT_COOL for engine in engines):
            failures.append("4002 鉴权被误记成额度冷却")

        text, error, calls = run_with({
            engine: raising("腾讯云识别失败：鉴权失败，未授权")
            for engine in engines
        })
        if error is None or calls != [engines[0]]:
            failures.append(f"鉴权文字错误不该换引擎：{error} / {calls}")

        for code, message, result in (
            (4003, "AppID 服务未开通", "未开通降级结果"),
            (4005, "账号欠费", "欠费降级结果"),
            ("Not support", "InvalidParameter Not support", "不支持降级结果"),
        ):
            text, error, calls = run_with({
                engines[0]: raising(f"腾讯云识别失败：{message}"),
                engines[1]: result,
            })
            if error is not None or text != result:
                failures.append(f"{code} 应降级到下一个引擎：{text!r} / {error}")
            if engines[0] not in asr_upload._TENCENT_COOL:
                failures.append(f"{code} 没有进入引擎冷却")
    finally:
        asr_upload._tencent_call = real_call
        asr_upload._TENCENT_COOL.clear()
    return failures


def case_stream_probe_reason() -> list[str]:
    """腾讯流式探测失败要给准确原因，不能再用“额度/欠费或未开通”糊过去。"""
    import asr_tencent_stream
    import asr_upload

    failures: list[str] = []
    real_probe = getattr(asr_tencent_stream, "engine_probe", None)
    real_ok = asr_tencent_stream.engine_ok

    def run_with(probe) -> tuple[str, Exception | None]:
        asr_tencent_stream.engine_probe = probe
        asr_tencent_stream.engine_ok = lambda *_a, **_k: False
        try:
            return asr_upload._tencent_stream_once(
                "app", "sid", "skey", "16k_zh", b"\x00\x00" * 10), None
        except RuntimeError as error:
            return "", error
        finally:
            if real_probe is None:
                try:
                    del asr_tencent_stream.engine_probe
                except AttributeError:
                    pass
            else:
                asr_tencent_stream.engine_probe = real_probe
            asr_tencent_stream.engine_ok = real_ok

    try:
        text, error = run_with(lambda *_a, **_k: (False, "4004 额度不足：资源包耗尽"))
        message = str(error or "")
        if text or "4004" not in message or "资源包" not in message:
            failures.append(f"流式探测失败没带出真实原因：{message!r}")
        if "额度/欠费或未开通" in message:
            failures.append(f"流式探测仍在用模糊错误：{message!r}")

        def auth_probe(*_a, **_k):
            raise RuntimeError("腾讯流式 16k_zh 鉴权失败（4002 签名错误）")

        text, error = run_with(auth_probe)
        message = str(error or "")
        if text or "4002" not in message or "鉴权" not in message:
            failures.append(f"流式 4002 鉴权原因丢了：{message!r}")
    finally:
        asr_tencent_stream.engine_ok = real_ok
        if real_probe is None:
            try:
                del asr_tencent_stream.engine_probe
            except AttributeError:
                pass
        else:
            asr_tencent_stream.engine_probe = real_probe
    return failures


def case_matrix_key_requirements() -> list[str]:
    """文件识别只要求 SecretId/SecretKey；缺 AppID 只影响流式。"""
    import asr_upload
    from lib import settings

    failures: list[str] = []
    real_keys = asr_upload._asr_keys
    real_run = asr_upload._run_service
    real_remember = asr_upload._remember
    real_settings_get = settings.get
    values = {"voice.asr_vendor": "tencent", "voice.asr_mode": "file",
              "voice.asr_service": "auto"}

    try:
        asr_upload._asr_keys = lambda _vendor: {
            "app_id": "", "secret_id": "sid", "secret_key": "skey"}
        asr_upload._remember = lambda *_a, **_k: None
        seen: list[str] = []

        def fake_run(service, _keys, _pcm):
            seen.append(service)
            return "文件识别结果"

        asr_upload._run_service = fake_run
        settings.get = lambda key, default=None: values.get(key, default)

        for service in ("auto", "tx_file_2", "tx_file_1", "tx_file_generic"):
            seen.clear()
            values["voice.asr_service"] = service
            try:
                text = asr_upload.recognize_by_matrix("file", "tencent", service, b"pcm")
            except Exception as error:  # noqa: BLE001 - 缺 AppID 不该让文件识别失败
                failures.append(f"腾讯文件 {service} 被 AppID 挡住：{error}")
                continue
            want = "tx_file_2" if service == "auto" else service
            if text != "文件识别结果" or seen != [want]:
                failures.append(f"腾讯文件 {service} 路由不对：{text!r} / {seen}")

        for service in ("auto", "tx_file_2"):
            values["voice.asr_service"] = service
            result = asr_upload.validate()
            if not result.get("ok"):
                failures.append(f"腾讯文件 {service} 自检被 AppID 挡住：{result}")

        asr_upload._asr_keys = lambda _vendor: {
            "app_id": "", "secret_id": "sid", "secret_key": ""}
        values["voice.asr_service"] = "auto"
        result = asr_upload.validate()
        if result.get("ok") or "SecretKey" not in str(result.get("reason")):
            failures.append(f"文件识别仍必须检查 SecretKey：{result}")

        asr_upload._asr_keys = lambda _vendor: {
            "app_id": "", "secret_id": "sid", "secret_key": "skey"}
        values.update({"voice.asr_mode": "stream", "voice.asr_service": "auto"})
        result = asr_upload.validate()
        if result.get("ok") or "AppID" not in str(result.get("reason")):
            failures.append(f"流式缺 AppID 自检应失败并点名 AppID：{result}")
        try:
            asr_upload.recognize_by_matrix("stream", "tencent", "tx_stream_2", b"pcm")
        except RuntimeError as error:
            if "AppID" not in str(error):
                failures.append(f"流式缺 AppID 执行侧没点名 AppID：{error}")
        else:
            failures.append("流式缺 AppID 执行侧被放行")
    finally:
        asr_upload._asr_keys = real_keys
        asr_upload._run_service = real_run
        asr_upload._remember = real_remember
        settings.get = real_settings_get
    return failures


def main() -> int:
    real_read = llm_pick.read_config
    real_plugin_cred = llm_pick._plugin_cred
    real_setting_text = llm_pick._setting_text
    try:
        # 全部假配置：不读本机 AstrBot 配置、插件设置或任何密钥。
        llm_pick.read_config = lambda: FAKE_CONFIG
        llm_pick._plugin_cred = lambda _field: ""
        llm_pick._setting_text = lambda _key: ""
        rows = llm_pick.stt_providers()
        ids = [row["id"] for row in rows]
        print("假配置下的清单：", ids)
        # 四家内建永远在（AstrBot 不在也能用），AstrBot 里多出来的追加在后面
        assert ids[:4] == BUILTIN_IDS, ids
        assert ids[4:] == ["glm_asr"], ids
        assert ids.count("doubao_asr") == 1, ids          # 同 id 不重复
        assert "off_asr" not in ids and "chat_one" not in ids, ids
        check_shape(rows)
        # 没有 key 也必须在列表里（2026-11-10 下拉全空的根因）
        assert all("key" in row for row in rows), rows
        fake_choices = llm_pick.stt_choices()
        assert fake_choices[0] == ("", "中台默认（小米）"), fake_choices
        assert [value for value, _title in fake_choices] == [""] + ids, fake_choices
        print("四家内建 + AstrBot 多出来的：", [title for _v, title in fake_choices])

        first = llm_pick.stt_conn("")
        assert first["id"] == rows[0]["id"], (first, rows[0])
        print("默认提供商（假配置）：", first.get("id"), first.get("model"))
    finally:
        llm_pick.read_config = real_read
        llm_pick._plugin_cred = real_plugin_cred
        llm_pick._setting_text = real_setting_text

    import numpy as np

    import asr_upload

    asr_upload._recognize_routed = lambda samples: None   # 本轮只测老路径

    # WAV 头：16k / 单声道 / 16bit
    wav = asr_upload._wav_bytes(np.zeros(1600, dtype=np.float32))
    with wave.open(io.BytesIO(wav)) as speaker:
        assert speaker.getframerate() == 16000
        assert speaker.getnchannels() == 1
        assert speaker.getsampwidth() == 2

    assert asr_upload._is_mimo({"type": "mimo_stt_api", "id": "mimo_stt"}) is True
    assert asr_upload._is_mimo({"type": "openai_stt", "id": "whisper"}) is False

    # 豆包走自己的 submit+query，不许被当成 OpenAI 兼容（2026-11-10 用户选豆包后
    # 现场报 unknown url type: '/audio/transcriptions'，就是没分流）
    seen = {}

    def fake_doubao(conn: dict, wav: bytes) -> str:
        seen["type"] = conn.get("type")
        seen["key"] = conn.get("key")
        return "豆包假结果"

    real_conn = asr_upload._conn
    real_doubao = asr_upload._recognize_doubao
    asr_upload._conn = lambda: {"id": "doubao_asr", "type": "doubao_asr_file",
                                "key": "k", "resource": "volc.seedasr.auc",
                                "model": "doubao_asr_file"}
    asr_upload._recognize_doubao = fake_doubao
    try:
        out = asr_upload.recognize(np.zeros(1600, dtype=np.float32))
    finally:
        asr_upload._conn = real_conn
        asr_upload._recognize_doubao = real_doubao
    assert out == "豆包假结果" and seen.get("type") == "doubao_asr_file", (out, seen)

    # 没 key 时要给一句人话，不能抛 urllib 的怪错误
    try:
        asr_upload._recognize_doubao({"key": ""}, b"RIFF")
    except RuntimeError as error:
        assert "API Key" in str(error), error
    else:
        raise AssertionError("缺 key 应该抛 RuntimeError")

    body, boundary = asr_upload._multipart({"model": "m"}, "voice.wav", b"RIFF")
    assert f"--{boundary}--" in body.decode("utf-8", "ignore")

    extra_failures: list[str] = []
    for case in (case_tencent_error_classification, case_stream_probe_reason,
                 case_matrix_key_requirements):
        try:
            extra_failures.extend(case())
        except Exception as error:  # noqa: BLE001 - 汇总报告，别只抛第一个
            extra_failures.append(f"{case.__name__} 执行失败：{error}")
    if extra_failures:
        for item in extra_failures:
            print("  [失败]", item)
        return 1

    print("PASS 语音识别：缺 key 也列出 / 协议分流 / WAV 封装 / 腾讯错误分类 / 文件密钥")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
