"""整段音频识别：显式厂商走 asr_matrix；跟随 AstrBot 时使用其提供商。

支持小米、豆包、腾讯、讯飞和 OpenAI 兼容识别。显式选择不静默换厂商；
只有跟随 AstrBot 的通用路径保留失败冷却与换后端。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
import uuid
import wave
from datetime import UTC, datetime

from lib import llm_pick, settings

_CACHE = {"conn": None, "at": 0.0}
SAMPLE_RATE = 16000
DOUBAO_BASE = "https://openspeech.bytedance.com/api/v3/auc/bigmodel"
DOUBAO_RESOURCE = "volc.seedasr.auc"
# 2026-11-12 实测：3063 次成功里中位 966ms、P99 2153ms、正常最长约 2.5s；
# 20 秒等于让上游挂了也要陪它等满，重试再等一遍 → 一句话卡 40 秒（麦克风主循环跟着停）。
# 6 秒是正常最长值的 2.4 倍，够用，失败也快点。
DOUBAO_WAIT = 6.0
DOUBAO_POLL = 0.12          # 两次 query 的间隔（秒）；原来固定 0.5 秒，纯空转
TENCENT_HOST = "asr.tencentcloudapi.com"
TENCENT_SERVICE = "asr"
TENCENT_ACTION = "SentenceRecognition"
TENCENT_VERSION = "2019-06-14"
TENCENT_REGION = "ap-shanghai"
#: 星火语音识别 v2 端点：需要单独开通，没开通会回 11201 licc failed
#: （RTASR LLM / 经典听写的地址与协议常量统一在 asr_xunfei_stream.py）
XUNFEI_HOST = "iat.cn-huabei-1.xf-yun.com"
XUNFEI_PATH = "/v1"


def _hmac_sha256(key: bytes, text: str) -> bytes:
    return hmac.new(key, text.encode("utf-8"), hashlib.sha256).digest()


def _tencent_headers(secret_id: str, secret_key: str, payload: bytes,
                     now: int | None = None, action: str = "") -> dict:
    """腾讯云 API 3.0 的 TC3-HMAC-SHA256 签名（和插件 sources/tencent.py 一致）。"""
    timestamp = int(time.time() if now is None else now)
    date = time.strftime("%Y-%m-%d", time.gmtime(timestamp))
    signed = "content-type;host"
    canonical_headers = ("content-type:application/json; charset=utf-8\n"
                         f"host:{TENCENT_HOST}\n")
    canonical_request = (f"POST\n/\n\n{canonical_headers}\n{signed}\n"
                         + hashlib.sha256(payload).hexdigest())
    scope = f"{date}/{TENCENT_SERVICE}/tc3_request"
    string_to_sign = ("TC3-HMAC-SHA256\n" + str(timestamp) + "\n" + scope + "\n"
                      + hashlib.sha256(canonical_request.encode("utf-8")).hexdigest())
    secret_date = _hmac_sha256(("TC3" + secret_key).encode("utf-8"), date)
    secret_service = _hmac_sha256(secret_date, TENCENT_SERVICE)
    secret_signing = _hmac_sha256(secret_service, "tc3_request")
    signature = hmac.new(secret_signing, string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()
    return {"Authorization": (f"TC3-HMAC-SHA256 Credential={secret_id}/{scope}, "
                              f"SignedHeaders={signed}, Signature={signature}"),
            "Content-Type": "application/json; charset=utf-8",
            "Host": TENCENT_HOST, "X-TC-Action": action or TENCENT_ACTION,
            "X-TC-Timestamp": str(timestamp), "X-TC-Version": TENCENT_VERSION,
            "X-TC-Region": TENCENT_REGION}


def _wav_pcm(wav: bytes) -> bytes:
    """从 wav 里取出裸 PCM（讯飞要 16k/16bit/单声道原始数据）。"""
    with wave.open(io.BytesIO(wav), "rb") as speaker:
        return speaker.readframes(speaker.getnframes())


def _xunfei_auth_url(api_key: str, api_secret: str,
                     host: str = "", path: str = "") -> str:
    """讯飞 HMAC-SHA256 签名拼出来的 wss 地址；host/path 不传就用星火那套。"""
    date = datetime.now(UTC).strftime("%a, %d %b %Y %H:%M:%S GMT")
    use_host = host or XUNFEI_HOST
    use_path = path or XUNFEI_PATH
    origin = f"host: {use_host}\ndate: {date}\nGET {use_path} HTTP/1.1"
    digest = hmac.new(api_secret.encode("utf-8"), origin.encode("utf-8"),
                      hashlib.sha256).digest()
    authorization_origin = (f'api_key="{api_key}", algorithm="hmac-sha256", '
                            f'headers="host date request-line", '
                            f'signature="{base64.b64encode(digest).decode()}"')
    return ("wss://" + use_host + use_path + "?" + urllib.parse.urlencode({
        "host": use_host, "date": date,
        "authorization": base64.b64encode(authorization_origin.encode()).decode()}))


def _conn() -> dict:
    """跟随 AstrBot 时，语音服务字段直接指定提供商；5 秒缓存。"""
    now = time.time()
    if _CACHE["conn"] is not None and now - _CACHE["at"] < 5.0:
        return _CACHE["conn"]
    try:
        chosen = str(settings.get("voice.asr_service") or "").strip()
        if chosen == "auto":
            chosen = ""
        conn = llm_pick.stt_conn(chosen)
    except Exception:  # noqa: BLE001 - 读不到配置就交上层报出原因
        conn = {}
    _CACHE["conn"] = conn
    _CACHE["at"] = now
    return conn or {}


# 后端失败冷却：同一个后端连续失败时，下一次自动换一家（2026-11-13）
_FAILOVER = {"key": "", "at": 0.0}
FAILOVER_COOLDOWN = 90.0


def _backend_key(conn: dict) -> str:
    """给一个连接算个稳定标识（provider id + 类型），用于冷却计数。"""
    return f"{conn.get('id') or conn.get('provider') or ''}|{conn.get('type') or ''}"


def _in_cooldown(conn: dict) -> bool:
    if not conn:
        return False
    key = _backend_key(conn)
    return bool(key) and _FAILOVER["key"] == key and (time.time() - _FAILOVER["at"]) < FAILOVER_COOLDOWN


def _mark_failed(conn: dict) -> None:
    key = _backend_key(conn)
    if key:
        _FAILOVER["key"] = key
        _FAILOVER["at"] = time.time()


def _next_conn(current: dict) -> dict:
    """换一个和当前不同、且有凭据的后端；找不到就返回空 dict。"""
    try:
        import llm_pick

        rows = llm_pick.providers("stt")
    except Exception:  # noqa: BLE001 - 拿不到列表就不换
        return {}
    current_key = _backend_key(current)
    for row in rows or []:
        try:
            conn = llm_pick.stt_conn(str(row.get("id") or ""))
        except Exception as error:  # noqa: BLE001 - 单个提供商读失败就跳过
            print(f"[识别] 读取提供商 {row.get('id')} 失败：{str(error)[:60]}", flush=True)
            continue
        if conn and _backend_key(conn) != current_key:
            return conn
    return {}


def warmup_host() -> str:
    """当前识别后端的主机名（给麦克风做 TCP/TLS 预热用）。

    显式选了厂商/服务时按实际协议分流：RTASR LLM、经典 IAT、星火 v2 是三个
    不同主机，不能一律预热 RTASR。跟 AstrBot 时仍按提供商类型猜。
    只返回主机名，不打接口：识别接口对太短的音频会一直等到超时。
    """
    try:
        vendor = str(settings.get("voice.asr_vendor") or "").strip()
        mode = str(settings.get("voice.asr_mode") or "stream").strip()
        service = str(settings.get("voice.asr_service") or "auto").strip()
    except Exception:  # noqa: BLE001 - 读不到设置就退回提供商类型
        vendor, mode, service = "", "stream", "auto"
    if vendor:
        if vendor == "xunfei":
            import asr_xunfei_stream

            if mode != "stream":
                return ""
            if service in ("", "auto", "xf_rtasr_llm"):
                return asr_xunfei_stream.RTASR_HOST
            if service == "xf_iat_classic":
                return asr_xunfei_stream.IAT_HOST
            if service.startswith("xf_iat_llm"):
                return XUNFEI_HOST
            return ""
        if vendor == "tencent":
            return TENCENT_HOST
        if vendor == "doubao":
            return "openspeech.bytedance.com"
        return ""
    conn = _conn()
    if not conn:
        return ""
    kind = str(conn.get("kind") or conn.get("type") or "").lower()
    if "tencent" in kind:
        return TENCENT_HOST
    if "xunfei" in kind:
        import asr_xunfei_stream

        return asr_xunfei_stream.RTASR_HOST
    if "doubao" in kind or "mimo" in kind:
        return "openspeech.bytedance.com"
    return ""


def _dispatch(conn: dict, wav: bytes) -> str:
    kind = str(conn.get("type") or "")
    if _is_mimo(conn):
        return _recognize_mimo(conn, wav)
    if kind == "doubao_asr_file":
        return _recognize_doubao(conn, wav)
    if kind == "tencent_asr_api3":
        return _recognize_tencent(conn, wav)
    if kind == "xunfei_iat_ws":
        return _recognize_xunfei(conn, wav)
    return _recognize_openai(conn, wav)


def _wav_bytes(samples) -> bytes:
    import numpy as np

    data = np.clip(np.asarray(samples, dtype=np.float32), -1.0, 1.0)
    pcm = (data * 32767.0).astype(np.int16).tobytes()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as speaker:
        speaker.setnchannels(1)
        speaker.setsampwidth(2)
        speaker.setframerate(SAMPLE_RATE)
        speaker.writeframes(pcm)
    return buffer.getvalue()


def _is_mimo(conn: dict) -> bool:
    text = (str(conn.get("type") or "") + " " + str(conn.get("id") or "")).lower()
    return "mimo" in text


def _recognize_mimo(conn: dict, wav: bytes) -> str:
    audio = "data:audio/wav;base64," + base64.b64encode(wav).decode()
    payload = json.dumps({
        "model": conn["model"],
        "messages": [{"role": "user", "content": [
            {"type": "input_audio", "input_audio": {"data": audio}}]}],
        "max_completion_tokens": 1024,
    }).encode("utf-8")
    request = urllib.request.Request(
        conn["base"].rstrip("/") + "/chat/completions", data=payload, method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + str(conn.get("key") or "")})
    with urllib.request.urlopen(request, timeout=60) as response:
        data = json.loads(response.read().decode("utf-8", "ignore"))
    choices = data.get("choices") or [{}]
    message = (choices[0] or {}).get("message") or {}
    return str(message.get("content") or message.get("reasoning_content") or "").strip()


def _doubao_headers(conn: dict, request_id: str) -> dict:
    return {"X-Api-Key": str(conn.get("key") or ""),
            "X-Api-Resource-Id": str(conn.get("resource") or DOUBAO_RESOURCE),
            "X-Api-Request-Id": request_id,
            "Content-Type": "application/json"}


def _recognize_doubao(conn: dict, wav: bytes) -> str:
    """豆包大模型录音文件识别：submit 提交，再每 0.5 秒 query 一次拿文字。

    协议和 STT 兼容插件 `sources/doubao.py` 一致（那份跑在 AstrBot 里，中台用不到，
    只能照同一套接口各实现一遍；改协议时两边一起改）。
    """
    if not str(conn.get("key") or "").strip():
        raise RuntimeError("豆包识别没有 API Key：去 AstrBot 的 STT 兼容插件设置页填")
    request_id = str(uuid.uuid4())
    payload = {"user": {"uid": "pymss"},
               "audio": {"format": "wav", "data": base64.b64encode(wav).decode("ascii")},
               "request": {"model_name": "bigmodel", "enable_itn": True,
                           "enable_punc": True, "show_utterances": True}}
    submit = urllib.request.Request(
        DOUBAO_BASE + "/submit", data=json.dumps(payload).encode("utf-8"),
        headers=_doubao_headers(conn, request_id), method="POST")
    with urllib.request.urlopen(submit, timeout=8) as response:
        status = response.headers.get("X-Api-Status-Code", "")
        body = response.read().decode("utf-8", "ignore")
    if status and status not in ("20000000", "20000001", "20000002"):
        raise RuntimeError(f"豆包 submit 失败 {status}: {body[:120]}")
    # 提交完立刻查，别先睡 0.5 秒：以前固定 sleep(0.5) 再轮询，实测 10 段真实音频
    # 中位 965 ms，改成立即查 + 120 ms 轮询后 753 ms，识别文本一字不差。
    deadline = time.time() + DOUBAO_WAIT
    wait = 0.0
    last_code = ""
    while time.time() < deadline:
        time.sleep(wait)
        wait = DOUBAO_POLL
        query = urllib.request.Request(
            DOUBAO_BASE + "/query", data=b"{}",
            headers=_doubao_headers(conn, request_id), method="POST")
        with urllib.request.urlopen(query, timeout=8) as response:
            code = response.headers.get("X-Api-Status-Code", "")
            body = response.read().decode("utf-8", "ignore")
            last_code = code or last_code
        if code in ("20000000", ""):
            try:
                result = (json.loads(body or "{}").get("result") or {})
            except json.JSONDecodeError:
                result = {}
            text = str(result.get("text") or "").strip()
            if text:
                return text
        elif code.startswith(("45", "55")):
            raise RuntimeError(f"豆包 query 失败 {code}: {body[:120]}")
    seconds = max(0.0, (len(wav) - 44) / (SAMPLE_RATE * 2))
    raise TimeoutError(
        f"豆包识别等结果超时（音频 {seconds:.1f}s，submit {status or '无'}，"
        f"最后 query {last_code or '无'}，req {request_id[:8]}）")


#: 腾讯云「一句话识别」（SentenceRecognition）支持的引擎。
#: 注意：这条 API 没有大模型引擎（16k_zh_large / 16k_zh_en / 16k_zh_en_2.0 都回
#: InvalidParameter Not support），大模型只在实时流式 asr/v2 里，两套名字别混用。
TENCENT_ENGINES = ("16k_zh", "16k_zh_edu", "16k_zh_dialect")
#: 引擎冷却表：{引擎: 解禁时间戳}。只有真正能换引擎的错误才进这里：
#: 4003 未开通 / 4004 额度 / 4005 欠费 / 引擎不支持。4002 是鉴权失败，必须原样抛出。
_TENCENT_COOL: dict[str, float] = {}
TENCENT_COOL_SECONDS = 300.0


def _tencent_engine_unusable(message: str) -> bool:
    """这个错误是否值得换下一个腾讯引擎（额度/未开通/欠费/不支持）。

    4002 鉴权失败不在此列：换引擎会用同一套 SecretId/SecretKey，只会重复失败，
    还会把“鉴权失败”伪装成“没有额度”。4005 才是欠费。
    """
    text = str(message or "")
    # 4002 / AuthFailure 是鉴权问题，哪怕原文还带“额度/欠费”也不能换引擎。
    if re.search(r"(?<!\d)4002(?!\d)", text) or "AuthFailure" in text:
        return False
    if re.search(r"(?<!\d)(4003|4004|4005)(?!\d)", text):
        return True
    # 没有明确码时，“鉴权/签名”仍是鉴权失败，不能被“未授权”字面带进降级。
    if "鉴权" in text or "签名" in text:
        return False
    words = ("UserHasNoAmount", "UserNotRegistered", "Resource pack",
             "资源包", "额度", "欠费", "未开通", "未授权",
             "Not support", "不支持")
    return any(word in text for word in words)


def tencent_engines(now: float | None = None) -> list[str]:
    """按优先级返回当前可试的引擎（冷却中的跳过，但全部冷却时保留最后一个兜底）。"""
    moment = time.time() if now is None else float(now)
    alive = [engine for engine in TENCENT_ENGINES
             if moment >= _TENCENT_COOL.get(engine, 0.0)]
    return alive or [TENCENT_ENGINES[-1]]


def _tencent_call(engine: str, secret_id: str, secret_key: str, wav: bytes) -> str:
    """用指定引擎跑一次一句话识别。"""
    payload = json.dumps({
        "EngSerViceType": engine, "SourceType": 1, "VoiceFormat": "wav",
        "Data": base64.b64encode(wav).decode("ascii"),
        "ProjectId": 0, "SubServiceType": 2,
    }).encode("utf-8")
    request = urllib.request.Request(
        f"https://{TENCENT_HOST}", data=payload, method="POST",
        headers=_tencent_headers(secret_id, secret_key, payload))
    with urllib.request.urlopen(request, timeout=30) as response:
        body = response.read().decode("utf-8", "ignore")
    result = (json.loads(body or "{}").get("Response") or {})
    error = result.get("Error") or {}
    if error:
        raise RuntimeError(f"腾讯云识别失败：{error.get('Code')} {error.get('Message')}")
    return str(result.get("Result") or "").strip()


def _recognize_tencent(conn: dict, wav: bytes) -> str:
    """腾讯云一句话识别（API 3.0）：TC3-HMAC-SHA256 签名，只要 SecretId/SecretKey。

    协议与 STT 兼容插件 `sources/tencent.py` 一致（那份跑在 AstrBot 里）。中台不依赖
    AstrBot，所以这份自己算签名；改协议要两边一起改。
    """
    secret_id = str(conn.get("key") or "").strip()
    secret_key = str(conn.get("key2") or "").strip()
    if not (secret_id and secret_key):
        raise RuntimeError("腾讯云识别缺密钥：设置里填 SecretId 和 SecretKey")
    last_error = None
    for engine in tencent_engines():
        try:
            text = _tencent_call(engine, secret_id, secret_key, wav)
        except RuntimeError as error:
            message = str(error)
            # 只有真正额度/未开通/欠费/引擎不支持才换下一个；4002 鉴权失败
            # 换引擎也没用，必须原样抛给调用方。
            if _tencent_engine_unusable(message):
                _TENCENT_COOL[engine] = time.time() + TENCENT_COOL_SECONDS
                print(f"[识别] 腾讯 {engine} 用不了（{message.split(':')[-1].strip()[:40]}），"
                      f"跳过 5 分钟", flush=True)
                last_error = error
                continue
            raise
        if text:
            if engine != TENCENT_ENGINES[0]:
                print(f"[识别] 腾讯降级到 {engine}", flush=True)
            return text
    if last_error is not None:
        raise last_error
    raise RuntimeError("腾讯云识别所有引擎都没出字")


def _xunfei_pause(seconds: float) -> None:
    """整段兜底也按官方 40ms 节奏喂帧；独立出来方便离线测试不真睡。"""
    time.sleep(seconds)


def _xunfei_classic(app_id: str, api_key: str, api_secret: str, pcm: bytes) -> str:
    """讯飞「语音听写」经典协议（ws-api.xfyun.cn/v2/iat）。

    协议细节统一在 asr_xunfei_stream：40ms / 1280 字节一帧，首帧 status=0，
    数据帧 status=1，最后一帧 status=2；business 用官方 eos（默认 2000ms），
    不再用 vad_eos。不传 dwa：wpgs 的动态修正在一次性识别里会拼出重复字。
    """
    import websocket

    import asr_xunfei_stream as xf

    try:
        ws = websocket.create_connection(
            xf.build_iat_url(api_key, api_secret), timeout=20)
    except Exception as error:  # noqa: BLE001 - 连接错误里可能带签名 URL
        raise RuntimeError(xf.redact(f"讯飞语音听写连接失败：{error}",
                                     api_key, api_secret)) from None
    pieces: list[str] = []
    finished = False
    try:
        try:
            for frame in xf.iat_frames(app_id, pcm):
                ws.send(json.dumps(frame, ensure_ascii=False))
                if frame.get("data", {}).get("status") != 0:
                    _xunfei_pause(xf.FRAME_SECONDS)
        except Exception as error:  # noqa: BLE001 - 发送失败也不能带签名 URL
            raise RuntimeError(xf.redact(f"讯飞语音听写发送失败：{error}",
                                         api_key, api_secret)) from None
        deadline = time.time() + xf.FALLBACK_READ_SECONDS
        while time.time() < deadline:
            try:
                raw = ws.recv()
            except Exception as error:  # noqa: BLE001 - 已收到的字不能丢
                if pieces:
                    break
                raise RuntimeError(xf.redact(f"讯飞语音听写读取失败：{error}",
                                             api_key, api_secret)) from None
            if not raw:
                break
            event = xf.parse_iat_message(raw, secrets=(api_key, api_secret))
            if event.error:
                raise RuntimeError(event.error)
            if event.text:
                pieces.append(event.text)
            if event.status == 2:
                finished = True
                break
        if pieces or finished:
            return "".join(pieces).strip()
        raise TimeoutError("讯飞语音听写等结果超时")
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001, S110 - 关连接失败没影响
            pass


def _recognize_xunfei(conn: dict, wav: bytes) -> str:
    """讯飞识别入口：实时转写大模型 → 星火 v2 → 经典听写。

    2026-11-14 实测两个账号、三种服务：
    - 实时转写大模型（RTASR LLM）0.45 秒出字，用户要求它优先；
    - 星火 v2 0.67 秒；老号 e3be19fe 没开通星火，会回 11201；
    - 经典听写 0.74 秒，几乎每个账号都开通。
    依次尝试，哪路出字就用哪路；三路全失败才报错。
    """
    import asr_xunfei_stream as xf

    app_id = str(conn.get("key") or "").strip()
    api_key = str(conn.get("key2") or "").strip()
    api_secret = str(conn.get("key3") or "").strip()
    if not (app_id and api_key and api_secret):
        raise RuntimeError("讯飞识别缺密钥：设置里填 APPID / APIKey / APISecret")
    pcm = _wav_pcm(wav)
    # 2026-11-14 实测（同一段 4.1 秒音频）：
    #   实时转写大模型 0.45s ｜ 星火 v2 0.67s ｜ 经典听写 0.74s
    # 用户要求大模型优先，所以顺序是 RTASR → 星火 → 经典，哪路出字就用哪路。
    for name, func in (("实时转写大模型", _xunfei_rtasr_llm),
                       ("星火 v2", _xunfei_spark),
                       ("经典听写", _xunfei_classic)):
        try:
            text = func(app_id, api_key, api_secret, pcm)
            if text:
                return text
        except Exception as error:  # noqa: BLE001 - 一路失败就换下一路
            detail = xf.redact(str(error), api_key, api_secret)
            print(f"[识别] 讯飞{name}不可用：{detail[:80]}", flush=True)
    raise RuntimeError("讯飞三路识别都没出字（大模型 / 星火 / 经典）")


def _xunfei_rtasr_llm(app_id: str, api_key: str, api_secret: str, pcm: bytes) -> str:
    """实时语音转写大模型（RTASR LLM）一次性用法：整段灌进去，拿最终文本。

    真·流式用法（边说边出字）在 asr_xunfei_stream；这里复用同一套地址签名、
    1280 字节分帧和结果解析，避免两份协议漂移。
    """
    import websocket

    import asr_xunfei_stream as xf

    session = str(uuid.uuid4())
    url = xf.build_rtasr_url(app_id, api_key, api_secret, session_id=session)

    try:
        ws = websocket.create_connection(url, timeout=30)
    except Exception as error:  # noqa: BLE001 - 连接错误里可能带签名 URL
        raise RuntimeError(xf.redact(f"讯飞实时转写连接失败：{error}",
                                     api_key, api_secret)) from None
    collected: dict[int, str] = {}
    finished = False
    try:
        try:
            for frame in xf.pcm_frames(pcm):
                ws.send_binary(frame)
                _xunfei_pause(xf.FRAME_SECONDS)
            ws.send(xf.rtasr_end_frame(session))
        except Exception as error:  # noqa: BLE001 - 发送失败也不能带签名 URL
            raise RuntimeError(xf.redact(f"讯飞实时转写发送失败：{error}",
                                         api_key, api_secret)) from None
        deadline = time.time() + xf.FALLBACK_READ_SECONDS
        while time.time() < deadline:
            try:
                raw = ws.recv()
            except Exception as error:  # noqa: BLE001 - 已收到的终句不能丢
                if collected:
                    break
                raise RuntimeError(xf.redact(f"讯飞实时转写读取失败：{error}",
                                             api_key, api_secret)) from None
            if not raw:
                break
            event = xf.parse_rtasr_message(raw, secrets=(api_key, api_secret))
            if event.error:
                raise RuntimeError(event.error)
            if event.kind == "final" and event.text:
                collected[event.seg_id or 0] = event.text
            if event.ls:
                finished = True
                break
        if collected or finished:
            return "".join(collected[key] for key in sorted(collected)).strip()
        raise TimeoutError("讯飞实时转写等结果超时")
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001, S110 - 关连接失败不影响结果
            pass


def _xunfei_spark(app_id: str, api_key: str, api_secret: str, pcm: bytes) -> str:
    """星火语音识别 v2（大模型）：header/parameter/payload 协议，wpgs 动态修正。"""
    import websocket

    ws = websocket.create_connection(
        _xunfei_auth_url(api_key, api_secret), timeout=30)
    segments: dict = {}
    try:
        ws.send(json.dumps({
            "header": {"app_id": app_id, "status": 0},
            "parameter": {"iat": {"domain": "spark_asr_v2", "language": "zh_cn",
                                  "accent": "mandarin", "dwa": "wpgs",
                                  "result": {"encoding": "utf8", "compress": "raw",
                                             "format": "json"}}},
            "payload": {"audio": {"encoding": "raw", "sample_rate": SAMPLE_RATE,
                                  "channels": 1, "bit_depth": 16, "seq": 1,
                                  "status": 0, "audio": ""}},
        }))
        seq = 2
        sent = 0
        while sent < len(pcm):
            piece = pcm[sent:sent + 2048]
            sent += len(piece)
            status = 2 if sent >= len(pcm) else 1
            ws.send(json.dumps({
                "header": {"app_id": app_id, "status": status},
                "payload": {"audio": {"encoding": "raw", "sample_rate": SAMPLE_RATE,
                                      "channels": 1, "bit_depth": 16, "seq": seq,
                                      "status": status,
                                      "audio": base64.b64encode(piece).decode("utf-8")}},
            }))
            seq += 1
        while True:
            raw = ws.recv()
            if not raw:
                break
            data = json.loads(raw)
            header = data.get("header") or {}
            if header.get("code") not in (None, 0):
                raise RuntimeError(f"讯飞返回错误 {header.get('code')}：{header.get('message')}")
            result = (data.get("payload") or {}).get("result") or {}
            text_b64 = result.get("text")
            if text_b64:
                detail = json.loads(base64.b64decode(text_b64).decode("utf-8"))
                words = "".join(cw.get("w", "")
                                for item in detail.get("ws") or []
                                for cw in item.get("cw") or [])
                span = detail.get("rg") or []
                if str(detail.get("pgs") or "apd") == "rpl" and len(span) == 2:
                    for old in range(int(span[0]), int(span[1]) + 1):
                        segments.pop(old, None)
                if detail.get("sn") and words:
                    segments[int(detail["sn"])] = words
            if result.get("status") == 2 or header.get("status") == 2:
                break
    finally:
        try:
            ws.close()
        except Exception:  # noqa: BLE001, S110 - 关连接失败不影响结果
            pass
    return "".join(segments[key] for key in sorted(segments)).strip()


def _multipart(fields: dict, file_name: str, file_bytes: bytes) -> tuple[bytes, str]:
    boundary = "----pymss" + str(int(time.time() * 1000))
    parts = []
    for name, value in fields.items():
        parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
                      f"{value}\r\n").encode())
    parts.append((f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
                  f"filename=\"{file_name}\"\r\nContent-Type: audio/wav\r\n\r\n").encode())
    parts.append(file_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(parts), boundary


def _recognize_openai(conn: dict, wav: bytes) -> str:
    body, boundary = _multipart({"model": conn["model"]}, "voice.wav", wav)
    request = urllib.request.Request(
        conn["base"].rstrip("/") + "/audio/transcriptions", data=body, method="POST",
        headers={"Content-Type": "multipart/form-data; boundary=" + boundary,
                 "Authorization": "Bearer " + str(conn.get("key") or "")})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read().decode("utf-8", "ignore")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return raw.strip()
    return str(data.get("text") or (data.get("data") or {}).get("text") or "").strip()


#: 最近一次成功使用的识别服务/引擎（/asr/state 用，设置页显示「当前」）
LAST_ROUTE: dict = {"vendor": "", "mode": "", "service": "", "engine": "", "at": 0.0}


def _remember(vendor: str, mode: str, service: str, engine: str = "") -> None:
    """记下这次用的服务/引擎，并落一份文件：控制台是另一个进程，读文件才看得到。"""
    LAST_ROUTE.update({"vendor": vendor, "mode": mode, "service": service,
                       "engine": engine, "at": time.time()})
    try:
        path = os.path.join(os.environ.get("PYMSS_DATA_DIR")
                            or os.path.join(os.path.dirname(os.path.abspath(__file__)), "data"),
                            "asr_last.json")
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as handle:
            json.dump(LAST_ROUTE, handle, ensure_ascii=False)
    except OSError:
        pass


def _asr_keys(vendor: str) -> dict:
    """某厂商的唯一一套密钥（从 AstrBot 插件配置读，中台不存第二份）。"""
    from lib import stt_creds

    if vendor == "tencent":
        app_id, secret_id, secret_key = stt_creds.tencent_triple()
        return {"app_id": app_id, "secret_id": secret_id, "secret_key": secret_key}
    if vendor == "xunfei":
        return {"app_id": stt_creds.get("xunfei_app_id"),
                "api_key": stt_creds.get("xunfei_api_key"),
                "api_secret": stt_creds.get("xunfei_api_secret")}
    return {"token": stt_creds.doubao_key()}


#: 能力矩阵里的密钥名 → _asr_keys() 的字段名（按厂商）。
_KEY_FIELDS = {
    "tencent": {"AppID": "app_id", "SecretId": "secret_id", "SecretKey": "secret_key"},
    "xunfei": {"APPID": "app_id", "APIKey": "api_key", "APISecret": "api_secret"},
    "doubao": {"APIKey": "token"},
}


def _required_keys(vendor: str, mode: str, service: str) -> list[tuple[str, str]]:
    """按能力矩阵和当前服务解析真正需要的密钥，返回 [(显示名, 字段名)]。

    腾讯流式要 AppID+SecretId+SecretKey；腾讯录音文件识别只要 SecretId+SecretKey。
    自检和执行都走这一份，避免“自检说缺 AppID、文件识别其实不需要”的不一致。
    """
    from lib import asr_matrix

    mapping = _KEY_FIELDS.get(vendor, {})
    required: list[tuple[str, str]] = []
    seen: set[str] = set()
    for name in asr_matrix.chain(vendor, mode, service):
        for label in asr_matrix.capability(name)["keys"]:
            field = mapping.get(label)
            if field and field not in seen:
                seen.add(field)
                required.append((label, field))
    return required


def _doubao_once(token: str, pcm: bytes) -> str:
    """豆包的整段识别（录音文件 auc / 流式 sauc 都用同一份实现兜住）。"""
    import numpy as np

    samples = np.frombuffer(pcm, dtype="int16").astype("float32") / 32768.0
    return _recognize_doubao({"type": "doubao_asr_file", "id": "doubao_asr",
                              "key": token}, _wav_bytes(samples))


def _tencent_stream_once(app_id: str, secret_id: str, secret_key: str,
                         engine: str, pcm: bytes) -> str:
    """把整段音频一次性灌进腾讯流式会话，取最终文本（麦克风整段场景用）。"""
    import asr_tencent_stream

    # 4004 是握手后异步推回来的；先探测一次，避免整段音频灌完才失败。
    # 探测结果带真实原因（4003 未开通 / 4004 额度 / 4005 欠费 / 4002 鉴权），
    # 不再把所有失败都糊成一句“不可用”。
    available, reason = asr_tencent_stream.engine_probe(
        app_id, secret_id, secret_key, engine)
    if not available:
        raise RuntimeError(reason or f"腾讯流式 {engine} 不可用")

    session = asr_tencent_stream.TencentStream(
        app_id, secret_id, secret_key, engine=engine, eos_silence=True, tag="识别")
    got: list[str] = []
    session._on_final = lambda text: got.append(text)
    session.start(timeout=10)
    try:
        payload = pcm
        for offset in range(0, len(payload), 6400):
            session.feed(payload[offset:offset + 6400])
        session.feed(b"\x00\x00" * 16000)
        for _ in range(60):
            if got:
                break
            time.sleep(0.05)
    finally:
        session.stop()
    return (got[-1] if got else "").strip()


def _tencent_file(secret_id: str, secret_key: str, engine: str, pcm: bytes) -> str:
    """腾讯录音文件识别：CreateRecTask 建任务 → 轮询 DescribeTaskStatus 取结果。"""
    import numpy as np

    wav = _wav_bytes(np.frombuffer(pcm, dtype="int16").astype("float32") / 32768.0)
    if len(wav) > 5 * 1024 * 1024:
        raise RuntimeError("音频超过 5MB，腾讯录音文件识别要传 URL 或先切片")

    def call(action: str, payload: dict) -> dict:
        body = json.dumps(payload).encode("utf-8")
        request = urllib.request.Request(
            f"https://{TENCENT_HOST}", data=body, method="POST",
            headers=_tencent_headers(secret_id, secret_key, body, action=action))
        with urllib.request.urlopen(request, timeout=30) as response:
            data = json.loads(response.read().decode("utf-8", "ignore") or "{}")
        result = data.get("Response") or {}
        error = result.get("Error") or {}
        if error:
            raise RuntimeError(f"腾讯录音文件识别失败：{error.get('Code')} {error.get('Message')}")
        return result

    created = call("CreateRecTask", {
        "EngineModelType": engine, "ChannelNum": 1, "ResTextFormat": 0,
        "SourceType": 1, "Data": base64.b64encode(wav).decode("ascii"),
        "DataLen": len(wav),
    })
    task_id = (created.get("Data") or {}).get("TaskId")
    if not task_id:
        raise RuntimeError("腾讯录音文件识别没返回 TaskId")
    for _ in range(120):
        time.sleep(1.0)
        status = call("DescribeTaskStatus", {"TaskId": int(task_id)})
        data = status.get("Data") or {}
        state = data.get("Status")
        if state == 2:      # 2 = 识别完成
            # Result 自带 [起,止] 时间轴，我们只要文字
            import re as _re

            raw_text = str(data.get("Result") or "")
            raw_text = _re.sub(r"\[\d+:\d+\.\d+,\d+:\d+\.\d+\]", "", raw_text)
            return raw_text.replace("\n", "").strip()
        if state == 3:      # 3 = 识别失败
            raise RuntimeError(f"腾讯录音文件识别失败：{data.get('ErrorMsg')}")
    raise RuntimeError("腾讯录音文件识别超时（120 秒）")


ENGINE_BY_SERVICE = {
    "tx_stream_2": "16k_zh_en_2.0", "tx_stream_1": "16k_zh_en", "tx_stream_generic": "16k_zh",
    "tx_file_2": "16k_zh_en_2.0", "tx_file_1": "16k_zh_en", "tx_file_generic": "16k_zh",
}


def _run_service(service: str, keys: dict, pcm: bytes) -> str:
    from lib import asr_matrix

    if service == "xf_rtasr_llm":
        return _xunfei_rtasr_llm(keys["app_id"], keys["api_key"], keys["api_secret"], pcm)
    if service == "xf_iat_classic":
        return _xunfei_classic(keys["app_id"], keys["api_key"], keys["api_secret"], pcm)
    if service in ("db_stream", "db_file"):
        return _doubao_once(keys["token"], pcm)
    if service.startswith("tx_stream_"):
        engine = {"tx_stream_2": "16k_zh_en_2.0", "tx_stream_1": "16k_zh_en",
                  "tx_stream_generic": "16k_zh"}[service]
        return _tencent_stream_once(keys["app_id"], keys["secret_id"],
                                    keys["secret_key"], engine, pcm)
    if service.startswith("tx_file_"):
        engine = {"tx_file_2": "16k_zh_en_2.0", "tx_file_1": "16k_zh_en",
                  "tx_file_generic": "16k_zh"}[service]
        return _tencent_file(keys["secret_id"], keys["secret_key"], engine, pcm)
    name = asr_matrix.SERVICES.get(service, (service, "", False))[0]
    raise RuntimeError(f"{name}尚未接入")


def recognize_by_matrix(mode: str, vendor: str, service: str, pcm: bytes) -> str:
    """按「厂商 · 模式 · 服务」识别；失败带提示，不偷偷换厂商。"""
    from lib import asr_matrix

    keys = _asr_keys(vendor)
    missing = [label for label, field in _required_keys(vendor, mode, service)
               if not str(keys.get(field) or "").strip()]
    if missing:
        raise RuntimeError(f"{asr_matrix.vendor_label(vendor)} 缺密钥：{'/'.join(missing)}"
                           f"（在 AstrBot 插件设置里填）")
    tried: list[str] = []
    last = None
    for name in asr_matrix.chain(vendor, mode, service):
        if not asr_matrix.SERVICES.get(name, ("", "", False))[2]:
            tried.append(f"{asr_matrix.label(name)}(未接入)")
            continue
        try:
            text = _run_service(name, keys, pcm)
        except Exception as error:  # noqa: BLE001 - 逐个试，最后统一报
            hint = asr_matrix.explain(str(error), vendor)
            tried.append(f"{asr_matrix.label(name)}({hint or str(error)[:40]})")
            last = error
            continue
        if text:
            engine = ENGINE_BY_SERVICE.get(name, "")
            _remember(vendor, mode, name, engine)
            return text
        tried.append(f"{asr_matrix.label(name)}(空结果)")
    hint = asr_matrix.explain(str(last), vendor) if last else ""
    raise RuntimeError(f"{asr_matrix.summary(mode, vendor, service)} 全部失败："
                       + "；".join(tried) + (f"。提示：{hint}" if hint else ""))


def _recognize_routed(samples):
    """显式厂商始终使用当前矩阵；跟随 AstrBot 才进入通用提供商路径。"""
    vendor = str(settings.get("voice.asr_vendor") or "").strip()
    if not vendor:
        return None
    mode = str(settings.get("voice.asr_mode") or "stream").strip()
    service = str(settings.get("voice.asr_service") or "auto").strip()
    pcm = _wav_pcm(_wav_bytes(samples))
    return recognize_by_matrix(mode, vendor, service, pcm)


def recognize(samples) -> str:
    """一句话的 float32 采样 → 识别文字；没有可用提供商时抛 RuntimeError。

    2026-11-14：设置里选了「模式 · 厂商 · 服务」就按矩阵路由；
    没选则保持老路径（读 AstrBot 的语音识别提供商）。
    """
    routed = _recognize_routed(samples)
    if routed is not None:
        return routed

    # 下面是老路径：读 AstrBot 的语音识别提供商。
    # 失败过的后端会冷却 90 秒；冷却期内自动换一家（换不到就照旧抛错，
    # 让 mic_listen 的重试至少有机会打到另一个后端）。
    conn = _conn()
    if not conn:
        raise RuntimeError("AstrBot 里没有可用的语音识别提供商")
    wav = _wav_bytes(samples)
    if _in_cooldown(conn):
        alt = _next_conn(conn)
        if alt:
            print(f"[识别] 主后端冷却中，改用 {_backend_key(alt)}", flush=True)
            conn = alt
    try:
        return _dispatch(conn, wav)
    except Exception:  # 这里就是要兜住所有识别异常去换家
        _mark_failed(conn)
        # 立刻换一家试一次：腾讯一句话识别没额度时，别让用户多等一轮重试
        alt = _next_conn(conn)
        if alt:
            print(f"[识别] {_backend_key(conn)} 失败，改用 {_backend_key(alt)}", flush=True)
            try:
                return _dispatch(alt, wav)
            except Exception:  # noqa: BLE001 - 备用也失败就记冷却，往上抛原始错误
                _mark_failed(alt)
        raise


def validate() -> dict:
    """校验当前实际路由；显式厂商和跟随 AstrBot 使用各自的配置。"""
    vendor = str(settings.get("voice.asr_vendor") or "").strip()
    if vendor:
        from lib import asr_matrix

        mode = str(settings.get("voice.asr_mode") or "stream")
        service = str(settings.get("voice.asr_service") or "auto")
        try:
            keys = _asr_keys(vendor)
        except Exception as error:  # noqa: BLE001 - 自检需要返回人话，不抛给界面
            return {"ok": False, "reason": f"读取{asr_matrix.vendor_label(vendor)}配置失败：{str(error)[:60]}"}
        missing = [label for label, field in _required_keys(vendor, mode, service)
                   if not str(keys.get(field) or "").strip()]
        if missing:
            return {"ok": False, "reason": f"{asr_matrix.vendor_label(vendor)}缺少密钥：{'/'.join(missing)}"}
        chain = asr_matrix.chain(vendor, mode, service)
        if service not in ("", "auto") and chain != [service]:
            return {"ok": False, "reason": "所选服务不属于当前厂商和识别模式，请重新选择"}
        if not any(asr_matrix.SERVICES.get(key, ("", "", False))[2] for key in chain):
            return {"ok": False, "reason": "当前选择没有已接入的识别服务，请重新选择"}
        return {"ok": True, "reason": ""}
    conn = _conn()
    if not conn:
        return {"ok": False, "reason": "跟随 AstrBot 的识别提供商不可用，请重新选择"}
    kind = str(conn.get("kind") or "")
    key1 = str(conn.get("key") or "").strip()
    key2 = str(conn.get("key2") or "").strip()
    key3 = str(conn.get("key3") or "").strip()
    if kind == "tencent_asr_api3" and not (key1 and key2):
        return {"ok": False, "reason": "腾讯云识别缺密钥：填 SecretId 和 SecretKey"}
    if kind == "doubao_asr_file" and not key1:
        return {"ok": False, "reason": "豆包识别缺 API Key"}
    if kind == "xunfei_iat_ws" and not (key1 and key2 and key3):
        return {"ok": False, "reason": "讯飞识别缺密钥：填 APPID / APIKey / APISecret"}
    if _is_mimo(conn) and not key1:
        return {"ok": False, "reason": "小米识别缺 API Key"}
    return {"ok": True, "reason": ""}


def provider_label() -> str:
    vendor = str(settings.get("voice.asr_vendor") or "").strip()
    if vendor:
        from lib import asr_matrix

        mode = str(settings.get("voice.asr_mode") or "stream")
        service = str(settings.get("voice.asr_service") or "auto")
        return asr_matrix.summary(mode, vendor, service)
    conn = _conn()
    if not conn:
        return "没有可用的语音识别提供商"
    label = str(conn.get("model") or "").strip() or str(conn.get("id") or "")
    return label.split("（")[0].strip()
