"""中台的开关与音频接口：音量、语音流、麦克风/桌面声音开关、环境音与网易云。

P7 拆分产物（第 7 步）：原来都在 hub.py 里。状态和 helper 从 hub_state 取。
"""
from __future__ import annotations

import asyncio
import concurrent.futures
import json
import os
import re
import threading
import time

from aiohttp import ClientSession, ClientTimeout, web

import ambient
import desktop_listen
import mic_listen
import queue_svc as queue
from hub_state import (
    HERE,
    LAST_ERROR,
    MIC_ENABLED,
    MIC_STATE,
    TTS_ACTIVE,
    TTS_API,
    TTS_TEXTS,
    VOICE_VOLUME_FILE,
    _voice_volume,
    _watch_tts_ready,
    log,
    mic_busy,
    on_barge,
    port_alive,
    record_error,
    tts_params,
)
from lib import tts_sync, tts_text


def _float(value, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _final_at(value) -> float:
    if isinstance(value, dict):
        return _float(value.get("last_final_at"))
    return _float(value)


def _evidence(info: dict, matrix) -> dict:
    """service -> {final_at, error_at, kind}；跨 mic/desktop 按时间合并。"""
    table: dict = {}

    def row(service: str) -> dict:
        service = str(service or "")
        return table.setdefault(service, {"final_at": 0.0, "error_at": 0.0,
                                          "kind": ""})

    def add_final(service, at) -> None:
        service = str(service or "")
        at = _final_at(at)
        if service and at > row(service)["final_at"]:
            row(service)["final_at"] = at

    def add_error(service, raw, at, vendor, stored_kind="") -> None:
        service = str(service or "")
        raw = str(raw or "").strip()
        at = _float(at)
        if not service or not raw or at <= 0:
            return
        kind = ""
        classifier = getattr(matrix, "error_kind", None)
        if callable(classifier):
            try:
                kind = str(classifier(raw, vendor) or "")
            except Exception:  # noqa: BLE001 - 分类失败保留 unknown
                kind = ""
        stored_kind = str(stored_kind or "")
        if not kind or (kind == "unknown" and stored_kind and stored_kind != "unknown"):
            kind = stored_kind or kind or "unknown"
        if at > row(service)["error_at"]:
            row(service)["error_at"] = at
            row(service)["kind"] = kind

    asr = info.get("asr") if isinstance(info.get("asr"), dict) else {}
    vendor = str(asr.get("vendor") or "")
    configured = str(asr.get("service") or "")
    stream_service = str(info.get("stream_service") or "")
    if not stream_service and configured not in ("", "auto"):
        stream_service = configured

    final_map = (info.get("stream_final_by_service")
                 or info.get("stream_finals_by_service")
                 or info.get("stream_final_at_by_service"))
    if isinstance(final_map, dict) and final_map:
        for service, value in final_map.items():
            add_final(service, value)
    elif stream_service:
        add_final(stream_service, info.get("stream_final_at")
                  or info.get("stream_last_final_at"))

    error_map = (info.get("stream_error_by_service")
                 or info.get("stream_errors_by_service")
                 or info.get("stream_error_at_by_service"))
    if isinstance(error_map, dict) and error_map:
        for service, value in error_map.items():
            if isinstance(value, dict):
                add_error(service, value.get("last_error"),
                          value.get("last_error_at"), vendor,
                          value.get("error_kind", ""))
            elif value:
                add_error(service, info.get("stream_last_error"), value, vendor)
    elif stream_service and str(info.get("stream_last_error") or ""):
        add_error(stream_service, info.get("stream_last_error"),
                  info.get("stream_last_error_at") or info.get("last_error_at"), vendor)

    desktop = info.get("desktop") if isinstance(info.get("desktop"), dict) else {}
    desktop_vendor = str(desktop.get("provider") or "")
    desktop_service = str(desktop.get("service") or "")
    d_final_map = (desktop.get("final_by_service")
                   or desktop.get("finals_by_service")
                   or desktop.get("final_at_by_service"))
    if isinstance(d_final_map, dict) and d_final_map:
        for service, value in d_final_map.items():
            add_final(service, value)
    elif desktop_service:
        add_final(desktop_service, desktop.get("last_final_at"))

    d_error_map = (desktop.get("error_by_service")
                   or desktop.get("errors_by_service")
                   or desktop.get("error_at_by_service"))
    if isinstance(d_error_map, dict) and d_error_map:
        for service, value in d_error_map.items():
            if isinstance(value, dict):
                add_error(service, value.get("last_error"),
                          value.get("last_error_at"), desktop_vendor,
                          value.get("error_kind", ""))
            elif value:
                add_error(service, desktop.get("last_error"), value, desktop_vendor)
    elif desktop_service and str(desktop.get("last_error") or ""):
        add_error(desktop_service, desktop.get("last_error"),
                  desktop.get("last_error_at"), desktop_vendor)

    last = info.get("last_route") if isinstance(info.get("last_route"), dict) else {}
    last_service = str(last.get("service") or "")
    last_at = _float(last.get("at"))
    if last_service and last_at > 0:
        add_final(last_service, last_at)
    return table


def _authorization(info: dict, matrix) -> dict:
    """按 service 的最近证据判授权；没有证据的服务保持缺省（未检测）。"""
    table: dict = {}
    labels = {"unauthorized": matrix.AUTHORIZATION_DENIED,
              "credentials": "密钥错误", "quota": "额度不足",
              "protocol": "协议不支持", "unknown": "未分类"}
    labels.update(getattr(matrix, "ERROR_KIND_LABELS", {}) or {})
    for service, evidence in _evidence(info, matrix).items():
        final_at = float(evidence.get("final_at") or 0.0)
        error_at = float(evidence.get("error_at") or 0.0)
        kind = str(evidence.get("kind") or "")
        if final_at > 0 and final_at >= error_at:
            table[service] = matrix.AUTHORIZATION_GRANTED
        elif error_at > 0:
            # 最近的真实错误输出它自己的分类文案，不拿 explain 的翻译猜。
            label = labels.get(kind)
            if label:
                table[service] = label
            elif kind in ("unauthorized", "credentials"):
                table[service] = matrix.AUTHORIZATION_DENIED
        elif final_at > 0:
            table[service] = matrix.AUTHORIZATION_GRANTED
    return table


async def handle_asr_state(request):
    """识别方案的真实状态：界面要显示「当前是流式还是整段」，不能只看下拉选项。"""
    try:
        import mic_listen

        info = mic_listen.runtime_state()
    except Exception as error:  # noqa: BLE001 - 读不到就返回原因
        return web.json_response({"ok": False, "error": str(error)[:80],
                                  "authorization": {}})
    # ok/reason 由 mic_listen.runtime_state 给出：缺密钥时界面要能看见（2026-11-11）
    info.setdefault("ok", True)
    # 2026-11-14：自检要同时看「电脑声音」这条链路
    try:
        from lib import asr_matrix
        from lib import settings as _st

        desktop_vendor = str(_st.get("desktop.asr_vendor") or "")
        desktop_service = str(_st.get("desktop.asr_service") or "auto")
        desktop_info = {
            "provider": desktop_vendor,
            "configured_service": desktop_service,
            "vad_silence_ms": int(_st.get("desktop.stt_vad_silence") or 600),
            "max_speak_ms": int(_st.get("desktop.stt_max_speak") or 8000),
        }
        # 桌面实际运行态覆盖空默认值：ready/active 不是配置，service/engine 是
        # 真正建起来的会话；配置里的 service 另存 configured_service。
        try:
            desktop_info.update(desktop_listen.runtime_state())
        except Exception as error:  # noqa: BLE001 - 运行态读不到也要给完整字段
            desktop_info["runtime_error"] = str(error)[:80]
        for key, default in (("ready", False), ("active", False), ("name", ""),
                             ("service", ""), ("engine", ""), ("finals", 0),
                             ("partials", 0), ("reason", ""), ("last_error", ""),
                             ("last_error_hint", ""), ("last_final_at", 0.0),
                             ("last_error_at", 0.0), ("last_error_kind", ""),
                             ("last_error_service", ""), ("finals_by_service", {}),
                             ("errors_by_service", {})):
            desktop_info.setdefault(key, default)
        desktop_info["provider"] = desktop_vendor
        desktop_info["configured_service"] = desktop_service
        info["desktop"] = desktop_info

        try:
            import asr_upload as _up

            info["last_route"] = dict(_up.LAST_ROUTE)
        except Exception:  # noqa: BLE001 - 没跑过识别就没有记录
            info["last_route"] = {}
        vendor = str(_st.get("voice.asr_vendor") or "")
        mode = str(_st.get("voice.asr_mode") or "stream")
        service = str(_st.get("voice.asr_service") or "auto")
        info["asr"] = {"mode": mode, "vendor": vendor, "service": service,
                       "chain": asr_matrix.chain(vendor, mode, service) if vendor else []}
        raw_error = str(info.get("stream_last_error") or "")
        if raw_error and not info.get("stream_last_error_hint"):
            info["stream_last_error_hint"] = str(
                asr_matrix.explain(raw_error, vendor) or "")
        raw_desktop_error = str(desktop_info.get("last_error") or "")
        if raw_desktop_error and not desktop_info.get("last_error_hint"):
            desktop_info["last_error_hint"] = str(
                asr_matrix.explain(raw_desktop_error, desktop_vendor) or "")
        info["authorization"] = _authorization(info, asr_matrix)
    except Exception as error:  # noqa: BLE001 - 自检字段失败不影响主状态
        info["selfcheck_error"] = str(error)[:80]
    info.setdefault("desktop", {
        "provider": "", "configured_service": "", "ready": False, "active": False,
        "name": "", "service": "", "engine": "", "finals": 0, "partials": 0,
        "reason": "", "last_error": "", "last_error_hint": "", "last_final_at": 0.0,
        "last_error_at": 0.0, "last_error_kind": "", "last_error_service": "",
        "finals_by_service": {}, "errors_by_service": {},
    })
    info.setdefault("authorization", {})
    return web.json_response(info)


# ---- 账号/服务探测：只认真实协议结果，不把「有密钥」当成「已开通」 ----
#: 单次协议探测的上限（秒）；到点必须有界返回，清理由探测线程继续完成。
PROBE_TIMEOUT_SECONDS = 8.0
#: 同时探测的服务数；腾讯三个引擎并发，不会把中台事件循环占住。
PROBE_CONCURRENCY = 4
#: 整段协议用的极短静音（秒）：只验证鉴权/协议，不产生可识别的语音费用。
PROBE_SILENCE_SECONDS = 0.2
#: stop() 之后等会话线程收尾的上限（秒）。
PROBE_JOIN_SECONDS = 5.0

PROBE_STATUS_NOT_WIRED = "未接入"
PROBE_STATUS_SEGMENT_ONLY = "仅整段"
PROBE_STATUS_CREDENTIALS = "密钥错误"
PROBE_STATUS_GRANTED = "已开通"
PROBE_STATUS_UNAUTHORIZED = "未开通"
PROBE_STATUS_QUOTA = "额度不足"
PROBE_STATUS_PROTOCOL = "协议不支持"
PROBE_STATUS_NETWORK = "连接失败"

PROBE_KIND_NOT_WIRED = "not_wired"
PROBE_KIND_SEGMENT_ONLY = "segment_only"
PROBE_KIND_CREDENTIALS = "credentials"
PROBE_KIND_GRANTED = "granted"
PROBE_KIND_UNAUTHORIZED = "unauthorized"
PROBE_KIND_QUOTA = "quota"
PROBE_KIND_PROTOCOL = "protocol"
PROBE_KIND_NETWORK = "network"
PROBE_KIND_UNKNOWN = "unknown"

_PROBE_STATUS_BY_KIND = {
    PROBE_KIND_NOT_WIRED: PROBE_STATUS_NOT_WIRED,
    PROBE_KIND_SEGMENT_ONLY: PROBE_STATUS_SEGMENT_ONLY,
    PROBE_KIND_CREDENTIALS: PROBE_STATUS_CREDENTIALS,
    PROBE_KIND_GRANTED: PROBE_STATUS_GRANTED,
    PROBE_KIND_UNAUTHORIZED: PROBE_STATUS_UNAUTHORIZED,
    PROBE_KIND_QUOTA: PROBE_STATUS_QUOTA,
    PROBE_KIND_PROTOCOL: PROBE_STATUS_PROTOCOL,
    PROBE_KIND_NETWORK: PROBE_STATUS_NETWORK,
    PROBE_KIND_UNKNOWN: PROBE_STATUS_NETWORK,
}

_PROBE_VENDOR_ALIASES = {
    "xunfei": "xunfei", "讯飞": "xunfei", "iflytek": "xunfei",
    "doubao": "doubao", "豆包": "doubao", "volc": "doubao", "火山": "doubao",
    "tencent": "tencent", "腾讯": "tencent", "腾讯云": "tencent",
    "tencentcloud": "tencent",
    "auto": "auto",
}

_PROBE_NETWORK_WORDS = (
    "连接失败", "连接超时", "连接中断", "握手超时", "握手异常", "网络", "超时",
    "断开", "timeout", "timed out", "connection", "connect", "dns", "tls",
    "ssl", "eof", "unreachable", "reset", "temporary failure",
)
_PROBE_SECRET_QUERY = re.compile(
    r"(?i)\b(accessKeyId|api[_-]?key|api[_-]?secret|signature|authorization|"
    r"secret[_-]?id|secret[_-]?key|token|x-api-key)=([^&\s]+)")
_PROBE_URL = re.compile(r"(?i)\b(?:wss?|https?)://\S+")


def _probe_redact(message, secrets=()) -> str:
    """错误文字里不能出现密钥、SecretId 或带签名的 URL。"""
    text = str(message or "")
    for secret in secrets:
        secret = str(secret or "")
        if secret:
            text = text.replace(secret, "***")
    text = _PROBE_SECRET_QUERY.sub(lambda match: f"{match.group(1)}=***", text)
    text = _PROBE_URL.sub("[已隐藏]", text)
    return text.strip()[:300]


def _probe_item(kind: str, message: str) -> dict:
    return {"allowed": kind in (PROBE_KIND_GRANTED, PROBE_KIND_NETWORK,
                                PROBE_KIND_UNKNOWN),
            "status": _PROBE_STATUS_BY_KIND[kind], "kind": kind,
            "message": str(message or "")[:300]}


def _probe_vendor(value) -> str:
    text = str(value or "").strip()
    if not text:
        return "auto"
    return _PROBE_VENDOR_ALIASES.get(text, _PROBE_VENDOR_ALIASES.get(text.lower(), ""))


def _probe_mode(value) -> str:
    text = str(value or "stream").strip().lower() or "stream"
    return text if text in ("stream", "file") else ""


def _probe_services(vendor: str, mode: str, raw) -> list:
    from lib import asr_matrix

    chain = asr_matrix.chain(vendor, mode, "auto")
    if not isinstance(raw, (list, tuple)):
        return list(chain)
    found = []
    for value in raw:
        key = str(value or "").strip()
        if key == "auto":
            candidates = chain
        else:
            candidates = [key] if key else []
        for candidate in candidates:
            if candidate not in found:
                found.append(candidate)
    return found


def _probe_silence_pcm() -> bytes:
    samples = max(1, int(16000 * PROBE_SILENCE_SECONDS))
    return b"\x00\x00" * samples


def _probe_secrets(keys: dict) -> tuple:
    return tuple(str(value or "") for value in (keys or {}).values() if str(value or ""))


def _probe_looks_network(message: str) -> bool:
    lower = str(message or "").lower()
    return any(word in lower for word in _PROBE_NETWORK_WORDS)


def _probe_kind_from_matrix(kind: str) -> str:
    from lib import asr_matrix

    return {
        asr_matrix.ERROR_UNAUTHORIZED: PROBE_KIND_UNAUTHORIZED,
        asr_matrix.ERROR_CREDENTIALS: PROBE_KIND_CREDENTIALS,
        asr_matrix.ERROR_QUOTA: PROBE_KIND_QUOTA,
        asr_matrix.ERROR_PROTOCOL: PROBE_KIND_PROTOCOL,
    }.get(str(kind or ""), "")


def _probe_segment_evidence(service: str, error) -> dict | None:
    """整段调用本身没出字，但原始协议已明确成功时，不能误报成连接失败。

    豆包文件识别对纯静音会 submit/query 成功但没有文本，最终抛等待超时；
    超时消息里的 `submit 2000000x` 是已受理的真实协议证据（鉴权已通过）。
    """
    if service == "db_file":
        match = re.search(r"submit\s+(2000000[0-2])", str(error or ""))
        if match:
            return _probe_item(PROBE_KIND_GRANTED,
                               f"豆包提交成功（{match.group(1)}，静音无文字）")
    return None


def _probe_failure(error, vendor: str, secrets=()) -> dict:
    """错误分类只认厂商原始码/协议文本；认不出来按可重试处理，不冒充未开通。"""
    from lib import asr_matrix

    raw = str(error or "")
    redacted = _probe_redact(raw, secrets)
    try:
        kind = _probe_kind_from_matrix(asr_matrix.error_kind(raw, vendor))
    except Exception:  # noqa: BLE001 - 分类失败也必须有界返回
        kind = ""
    if kind:
        return _probe_item(kind, redacted or _PROBE_STATUS_BY_KIND[kind])
    if isinstance(error, (TimeoutError, OSError, ConnectionError)) \
            or _probe_looks_network(raw):
        return _probe_item(PROBE_KIND_NETWORK, redacted or "连接或握手失败，允许重试")
    return _probe_item(PROBE_KIND_UNKNOWN, redacted or "探测未得到可分类的结论，允许重试")


def _make_xunfei_rtasr_session(keys: dict, timeout: float):
    """真实的 RTASR LLM 会话：start() 必须等到 data.action=started。"""
    import asr_xunfei_stream

    return asr_xunfei_stream.open_stream(
        "xf_rtasr_llm", str(keys.get("app_id") or ""),
        str(keys.get("api_key") or ""), str(keys.get("api_secret") or ""),
        handshake_timeout=max(1.0, min(float(timeout), 10.0)), tag="探测")


def _make_doubao_stream_session(keys: dict, timeout: float):
    """豆包真实流式会话：start() 会发请求帧并等第一帧二进制响应。"""
    import asr_doubao_stream

    return asr_doubao_stream.StreamRecognizer(
        str(keys.get("token") or ""), tag="探测")


async def _probe_in_thread(func, *args, timeout: float):
    """有界等待：超时只丢等待方，daemon 线程自己收尾，不占中台事件循环/线程池。"""
    future = concurrent.futures.Future()

    def runner() -> None:
        try:
            result = func(*args)
        except BaseException as error:  # noqa: BLE001 - 线程里的异常原样交回等待方
            try:
                future.set_exception(error)
            except concurrent.futures.InvalidStateError:
                pass  # 等待方已经超时，结果不再有人接收
        else:
            try:
                future.set_result(result)
            except concurrent.futures.InvalidStateError:
                pass  # 等待方已经超时，结果不再有人接收

    threading.Thread(target=runner, name="asr-probe", daemon=True).start()
    return await asyncio.wait_for(asyncio.wrap_future(future), timeout=timeout)


def _probe_session_sync(make, timeout: float) -> None:
    """建会话 → 真实握手 → 无论成败都 stop/join，不留计费会话。"""
    session = make(timeout)
    try:
        session.start(timeout=timeout)
    finally:
        try:
            session.stop()
        except Exception:  # noqa: BLE001, S110 - 清理失败不能覆盖真实探测结果
            pass
        try:
            session.join(timeout=PROBE_JOIN_SECONDS)
        except TypeError:  # 老假会话/老实现不接受 timeout
            try:
                session.join()
            except Exception:  # noqa: BLE001, S110 - 清理失败不能覆盖真实探测结果
                pass
        except Exception:  # noqa: BLE001, S110 - 清理失败不能覆盖真实探测结果
            pass


async def _probe_session(make, timeout: float) -> dict:
    await _probe_in_thread(_probe_session_sync, make, timeout, timeout=timeout)
    return _probe_item(PROBE_KIND_GRANTED, "真实协议握手成功，探测会话已关闭")


async def _probe_segment(service: str, keys: dict, timeout: float) -> dict:
    import asr_upload

    pcm = _probe_silence_pcm()
    await _probe_in_thread(asr_upload._run_service, service, dict(keys), pcm,
                           timeout=timeout)
    return _probe_item(PROBE_KIND_GRANTED, "真实整段协议调用成功")


def _probe_tencent_sync(keys: dict, service: str) -> dict:
    import asr_tencent_stream
    import asr_upload

    engine = str(asr_upload.ENGINE_BY_SERVICE.get(service) or "")
    if not engine:
        return _probe_item(PROBE_KIND_PROTOCOL, f"{service} 没有对应的腾讯真实引擎")
    available, reason = asr_tencent_stream.engine_probe(
        str(keys.get("app_id") or ""), str(keys.get("secret_id") or ""),
        str(keys.get("secret_key") or ""), engine)
    if available:
        return _probe_item(PROBE_KIND_GRANTED, f"真实流式握手成功（{engine}）")
    return _probe_failure(reason or f"{engine} 握手未通过", "tencent",
                          _probe_secrets(keys))


async def _probe_tencent(keys: dict, service: str, timeout: float) -> dict:
    return await _probe_in_thread(_probe_tencent_sync, dict(keys), service,
                                  timeout=timeout)


def _probe_missing_keys(vendor: str, mode: str, service: str, keys: dict) -> list:
    import asr_upload

    required = asr_upload._required_keys(vendor, mode, service)
    return [label for label, field in required
            if not str((keys or {}).get(field) or "").strip()]


async def _probe_service(vendor: str, mode: str, service: str,
                         require_continuous: bool, keys: dict,
                         keys_error: str) -> dict:
    from lib import asr_matrix

    cap = asr_matrix.capability(service)
    if cap["vendor"] != vendor or cap["mode"] != mode:
        return _probe_item(PROBE_KIND_NOT_WIRED, "服务不属于当前厂商和模式")
    if not cap["wired"]:
        return _probe_item(PROBE_KIND_NOT_WIRED, "当前代码未接入这个服务")
    if require_continuous and not cap["continuous"]:
        return _probe_item(PROBE_KIND_SEGMENT_ONLY,
                           "该服务只能整段识别，不支持持续流式")
    if keys_error:
        return _probe_item(PROBE_KIND_CREDENTIALS, f"读取密钥失败：{keys_error}")
    try:
        missing = _probe_missing_keys(vendor, mode, service, keys)
    except Exception as error:  # noqa: BLE001 - 自检失败按密钥错误返回
        return _probe_item(PROBE_KIND_CREDENTIALS,
                           f"检查密钥失败：{_probe_redact(error, _probe_secrets(keys))}")
    if missing:
        return _probe_item(PROBE_KIND_CREDENTIALS, f"缺少密钥：{'/'.join(missing)}")

    timeout = float(PROBE_TIMEOUT_SECONDS)
    secrets = _probe_secrets(keys)
    try:
        if service == "xf_rtasr_llm":
            return await _probe_session(
                lambda seconds: _make_xunfei_rtasr_session(keys, seconds), timeout)
        if service == "db_stream":
            return await _probe_session(
                lambda seconds: _make_doubao_stream_session(keys, seconds), timeout)
        if service.startswith("tx_stream_"):
            return await _probe_tencent(keys, service, timeout)
        if service in ("xf_iat_classic", "db_file") or service.startswith("tx_file_"):
            return await _probe_segment(service, keys, timeout)
        return _probe_item(PROBE_KIND_PROTOCOL, "当前代码没有这个服务的真实探测协议")
    except Exception as error:  # noqa: BLE001 - 逐个服务失败不能拖垮整次探测
        evidence = _probe_segment_evidence(service, error)
        if evidence is not None:
            return evidence
        return _probe_failure(error, vendor, secrets)


async def handle_asr_probe(request):
    """POST /asr/probe：按真实协议逐服务探测账号/服务状态。

    输入：{"vendor": "tencent", "mode": "stream", "services": [...],
           "require_continuous": false}
    输出：{"ok", "vendor", "mode", "checked_at", "authorization", "results"}。
    `authorization` 与 `results[*].status` 使用同一套文案；`auto` 不返回虚构服务。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 请求体坏了也要回 JSON
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    vendor = _probe_vendor(payload.get("vendor"))
    mode = _probe_mode(payload.get("mode"))
    checked_at = round(time.time(), 3)
    if not mode:
        return web.json_response({
            "ok": False, "vendor": vendor, "mode": str(payload.get("mode") or ""),
            "checked_at": checked_at, "authorization": {}, "results": {},
            "error": "mode 必须是 stream 或 file",
        }, status=400)
    if vendor == "auto":
        # 没有具体厂商就没有真实服务可探；宁可直接返回空，不拿矩阵猜一家。
        return web.json_response({
            "ok": True, "vendor": "auto", "mode": mode,
            "checked_at": checked_at, "authorization": {}, "results": {},
        })
    if not vendor:
        return web.json_response({
            "ok": False, "vendor": str(payload.get("vendor") or ""), "mode": mode,
            "checked_at": checked_at, "authorization": {}, "results": {},
            "error": "不支持的厂商",
        }, status=400)

    services = _probe_services(vendor, mode, payload.get("services"))
    if not services:
        return web.json_response({
            "ok": True, "vendor": vendor, "mode": mode,
            "checked_at": checked_at, "authorization": {}, "results": {},
        })
    keys: dict = {}
    keys_error = ""
    try:
        import asr_upload

        keys = await asyncio.to_thread(lambda: dict(asr_upload._asr_keys(vendor) or {}))
    except Exception as error:  # noqa: BLE001 - 读配置失败要变成每个服务的可读状态
        keys_error = _probe_redact(error)

    require_continuous = bool(payload.get("require_continuous"))
    semaphore = asyncio.Semaphore(PROBE_CONCURRENCY)

    async def run(service: str) -> dict:
        async with semaphore:
            return await _probe_service(vendor, mode, service, require_continuous,
                                        keys, keys_error)

    outcomes = await asyncio.gather(*(run(service) for service in services),
                                    return_exceptions=True)
    results = {}
    for service, outcome in zip(services, outcomes):
        if isinstance(outcome, BaseException):
            outcome = _probe_failure(outcome, vendor, _probe_secrets(keys))
        results[service] = outcome
    return web.json_response({
        "ok": True, "vendor": vendor, "mode": mode,
        "checked_at": round(time.time(), 3),
        "authorization": {service: item["status"] for service, item in results.items()},
        "results": results,
    })


async def handle_voice_volume(request):
    if request.method == "GET":
        return web.json_response({"ok": True, "volume": _voice_volume()})
    try:
        payload = await request.json(loads=json.loads)
        value = max(0.0, min(1.0, float(payload.get("value", 0.7))))
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        return web.json_response({"ok": False, "error": "value 不合法"})
    try:
        with open(VOICE_VOLUME_FILE, "w", encoding="utf-8") as handle:  # noqa: ASYNC230 - 读写小配置文件，很快
            json.dump({"volume": value}, handle)
    except OSError as error:
        return web.json_response({"ok": False, "error": str(error)[:80]})
    return web.json_response({"ok": True, "volume": value})


async def handle_volume(request):
    payload = await request.json(loads=json.loads)
    try:
        value = float(payload.get("value", -1))
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        value = -1
    # apply_volume 是同步阻塞：全进程扫 ffplay + pycaw 逐个会话设音量（实测 22~30ms，
    # 进程多时更久，避让/渐变里同款调用本来就在线程里跑）。扔线程，别让事件循环陪着等。
    applied = await asyncio.to_thread(queue.apply_volume, None if value < 0 else value)
    # 回包给「基础音量」，不是乘完响度/压低后的实际值：客户端照着回包再写一次的话，
    # 会把 0.7 写成 0.36、下一次写成 0.14，越乘越小（2026-11-01 查过一轮）。
    return web.json_response({"ok": True, "volume": round(queue._base(), 2), "applied": round(applied, 2)})


#: 短句阈值（字符）：欢迎/感谢/一句回话这类，整段合成再量时长才划算。
SHORT_LINE_CHARS = 20
#: 语速基准（字/秒），用来估「这句该有多长」。
CHARS_PER_SECOND = 4.8
#: 超过预期这么多倍就算拖长（实测同一句 2.54s 偶发 4.74s，约 1.9 倍）。
SHORT_LINE_MAX_RATIO = 2.2
#: 明显短于这个比例算被截断/漏字。
SHORT_LINE_MIN_RATIO = 0.4


def short_line_abnormal(seconds: float, chars: int) -> bool:
    """短句合成出来的时长是否离谱（拖长或过短）。

    2026-11-14 实测：同一句「哟，米塔，又来了啊」8 次里 1 次 4.74 秒、1 次 3.10 秒，
    其余 2.54 秒；欢迎/关注/礼物正好都在这个长度段，主播听到的就是「怪叫、拖很长」。
    正常对话句子长，比例上就不容易触发。
    """
    if chars <= 0 or seconds <= 0:
        return False
    expected = max(0.8, float(chars) / CHARS_PER_SECOND)
    ratio = float(seconds) / expected
    return ratio > SHORT_LINE_MAX_RATIO or ratio < SHORT_LINE_MIN_RATIO


async def _tts_bytes(body: dict, timeout: float = 60.0) -> bytes:
    """向 9880 要一次整段 PCM（非流式），返回原始字节。"""
    async with (
        ClientSession(timeout=ClientTimeout(total=timeout)) as session,
        session.post(TTS_API, json=body) as upstream,
    ):
        if upstream.status != 200:
            detail = await upstream.text()
            raise RuntimeError(f"9880 返回 {upstream.status}: {detail[:80]}")
        return await upstream.read()


async def handle_tts_stream(request):
    FIRST_CHUNK = {"done": False}
    """文字 → 流式 PCM（s16le/32k/单声道），首包约 0.8 秒，适配器边收边播。"""
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    text = str(payload.get("text") or request.query.get("text") or "").strip()
    if not text:
        return web.json_response({"ok": False, "error": "text 为空"}, status=400)
    # 先过一遍筛：9880 的中文前端遇到假名/符号/组合符会在 200 之后掐断连接，
    # 这边只看到 aiohttp 的 TransferEncodingError（那个 400 不是上游状态码），
    # 一条哑火回复还会让守护把语音合成重启。过滤规则见 lib/tts_text.py。
    spoken, skipped = tts_text.clean(text)
    if not spoken:
        log.warning(f"语音合成整段跳过：没有能念的字（{text[:40]}）")
        return web.json_response({"ok": False, "error": "文本没有可朗读的内容"}, status=400)
    if skipped:
        log.info(f"语音合成跳过念不出的段：{skipped}")
    TTS_TEXTS.append((text, time.time()))
    # 音色固定用插件配置里的 default_params（和 1.1.83 之前一致）：中台不再按关键词换情绪，
    # 只在控制台起来时把 9880 的权重对齐到插件选的那一套。
    params = tts_params()
    if not params:
        return web.json_response({"ok": False, "error": "没有可用的 TTS 配置"}, status=503)
    body = dict(params)
    # 2026-11-14 改 cut5 → cut0：cut5 按标点切段再硬拼接，接缝落在句尾，听起来是
    # 「最后几个字电音」，而且每段之间插 0.3 秒静音，同一句时长要长 25–40%。
    # 实测同一句 13 字：cut5 5.00 秒 / 噪声帧 12；cut0 3.06 秒 / 噪声帧 4。
    # 代价是首包从 ~1.1 秒变成 ~2.2 秒（整句一次合成），拿延迟换干净。
    body.update({"text": spoken[:200], "text_lang": "zh", "streaming_mode": True,
                 "media_type": "raw", "text_split_method": "cut0"})
    headers = {"Content-Type": "application/octet-stream",
               "Cache-Control": "no-store",
               "X-Sample-Rate": "32000"}
    response = web.StreamResponse(headers=headers)
    await response.prepare(request)
    TTS_ACTIVE["count"] += 1
    TTS_ACTIVE["at"] = time.time()
    if len(spoken) <= SHORT_LINE_CHARS:
        # 短句先整段合成再量时长：拖长/过短只记一条日志，不重试。
        # 2026-11-15：原来重试一次，但合成是确定性的（同一句连合 6 次极差 0.00 秒，
        # 见 _tools/probe_tts_repeat.py），重试只会多烧一次合成、让这句多等 1–2 秒，
        # 结果仍然照播。实测「别硬猜」3 字 2.30 秒（其中 1.91 秒真在说话，尾静音固定 0.34 秒），
        # 属于正常慢句，不是怪叫。
        short_body = dict(body)
        short_body.update({"streaming_mode": False, "media_type": "raw"})
        try:
            data = await _tts_bytes(short_body)
        except Exception as error:  # noqa: BLE001 - 上游失败后继续走下面的流式分支
            log.warning("[语音合成] 短句整段合成失败，退回流式：%s", str(error)[:80])
        else:
            if not data:
                log.warning("[语音合成] 短句整段返回空音频，退回流式")
            else:
                seconds = len(data) / 2.0 / 32000.0
                if short_line_abnormal(seconds, len(spoken)):
                    log.warning("[语音合成] 短句时长异常 %.2fs（%d 字，预期≈%.2fs），照播：%s",
                                seconds, len(spoken),
                                max(0.8, len(spoken) / CHARS_PER_SECOND), spoken[:20])
                LAST_ERROR.update({"text": "", "at": 0.0})
                try:
                    await response.write(data)
                except Exception as error:  # noqa: BLE001 - 写出失败不能再去触发流式重试
                    message = str(error).lower()
                    if any(word in message for word in ("closing transport", "broken pipe",
                                                        "connection reset", "cannot write")):
                        log.info("短句语音客户端断开：%s", str(error)[:80])
                    else:
                        record_error("短句语音", error)
                finally:
                    TTS_ACTIVE["count"] = max(0, TTS_ACTIVE["count"] - 1)
                try:
                    await response.write_eof()
                except Exception:  # noqa: BLE001, S110 - 客户端可能已经走了
                    pass
                return response
    sent = 0  # 已经写给客户端的字节数：流被掐断时要知道走到哪了
    try:
        async with ClientSession(timeout=ClientTimeout(total=60)) as session:  # noqa: SIM117 - 两层 async with 更贴近上游调用链
            async with session.post(TTS_API, json=body) as upstream:
                if upstream.status != 200:
                    text_err = await upstream.text()
                    raise RuntimeError(f"9880 返回 {upstream.status}: {text_err[:80]}")
                async for chunk in upstream.content.iter_chunked(4096):
                    if not FIRST_CHUNK["done"]:
                        FIRST_CHUNK["done"] = True
                        LAST_ERROR.update({"text": "", "at": 0.0})  # 通了就把旧错误清掉
                    TTS_ACTIVE["at"] = time.time()
                    # 动作和口型本来就不该在这里写：这条流是「合成」，不是「出声」。
                    # 适配器有提前合成，合成完可能过十几秒才播，这里写 talking 会和
                    # 真正播放时的状态打架（以前就是合成结束写 idle，嘴还没张就回待机了）。
                    # 现在也都不写了，桌宠动作由它自己决定。
                    try:
                        import numpy as _np
                        if len(chunk) >= 2:
                            _samples = _np.frombuffer(chunk[:len(chunk) // 2 * 2], dtype=_np.int16)
                            if _samples.size:
                                queue.voice_level(float(_np.sqrt((_samples.astype(_np.float32) ** 2).mean())))
                    except Exception:  # noqa: BLE001, S110 - 语音流出错就记日志/跳过，不能挂住请求
                        pass
                    sent += len(chunk)
                    await response.write(chunk)
    except Exception as error:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        message = str(error).lower()
        # 客户端（播放器/适配器）中途断开是正常的，别把它当故障，更别让 /health 变红
        if any(word in message for word in ("closing transport", "broken pipe",
                                            "connection reset", "cannot write")):
            log.info(f"语音流客户端断开：{str(error)[:80]}")
        elif tts_text.is_stream_cut(error):
            # 上游 200 之后把流掐断：异常发生在 9880 的流式生成器里，我们收不到原因。
            # 只记日志、不写 LAST_ERROR——这不是「语音合成服务坏了」，写进去会让 /health
            # 红 2 分钟，守护还会按 3 次「流式语音 ERROR」重启 9880（2026-11-12 查到的 16 次
            # 重启都是这么来的）。真正的服务没起是下面的 record_error 分支。
            log.error(f"语音合成流被上游掐断（已发 {sent} 字节，原文字 {len(text)}，"
                      f"送进去 {len(spoken)} 字）：{str(error)[:60]}")
        else:
            record_error("流式语音", error)
    finally:
        # 只收回「合成中」计数。说话状态、动作、音乐避让都由适配器按真实播放上报
        # （/mic/state），这里不再抢先写 idle / 恢复音量：提前合成时流的结束远早于出声。
        TTS_ACTIVE["count"] = max(0, TTS_ACTIVE["count"] - 1)
    try:
        await response.write_eof()
    except Exception:  # noqa: BLE001, S110 - 语音流出错就记日志/跳过，不能挂住请求
        pass
    return response


async def handle_tts_sync(request):
    """看「打开控制台时做过的那次模型比对」的结果：插件选了什么、上次记下什么。"""
    try:
        # status 会扫进程 + 读小 JSON：扔线程里，别占着事件循环
        info = await asyncio.to_thread(tts_sync.status)
        return web.json_response({"ok": True, **info})
    except Exception as error:  # noqa: BLE001 - 查不到要回 JSON，别挂住请求
        record_error("查语音同步状态", error)
        return web.json_response({"ok": False, "error": str(error)[:100]}, status=500)


async def handle_desktop_enable(request):
    """控制台「听电脑声音」开关：关就停回环监听，开就重新接上。"""
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    want = bool(payload.get("on"))
    try:
        from lib import settings
        settings.set("desktop.enabled", want)
    except Exception as error:  # noqa: BLE001 - 落盘失败要在日志里说出来，别装作成功
        record_error("保存电脑声音开关", error)
    if want:
        desktop_listen.stop()
        desktop_listen.start(
                             printer=lambda msg: log.warning(msg) if "失败" in msg else log.info(msg))
        log.info("电脑声音：开（已重新接上回环）")
    else:
        desktop_listen.stop()
        log.info("电脑声音：关（已停掉回环监听）")
    return web.json_response({"ok": True, "on": want})


async def handle_mic_reload(request):
    """设置里改了识别方案/凭据/流式开关：重开一次麦克风，让新配置真的生效。

    不重开的话，流式会话只在启动时判定一次，凭据填好了也不会切过去（2026-11-09 用户反馈）。
    """
    try:
        if not MIC_ENABLED.get("on"):
            return web.json_response({"ok": True, "reloaded": False, "reason": "麦克风没开"})
        mic_listen.stop()
        mic_listen.start(mic_busy,
                         printer=lambda msg: log.warning(msg) if "失败" in msg else log.info(msg),
                         on_barge=on_barge)
        log.info("麦克风已按新设置重载")
        return web.json_response({"ok": True, "reloaded": True})
    except Exception as error:  # noqa: BLE001 - 重载失败要回 JSON
        record_error("重载麦克风", error)
        return web.json_response({"ok": False, "error": str(error)[:80]})

async def handle_mic_enable(request):
    """控制台里的「读麦克风」开关：关就停采集，开就重开设备，确保一定能听见。"""
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    want = bool(payload.get("on"))
    MIC_ENABLED["on"] = want
    try:
        from lib import settings
        settings.set("mic.enabled", want)
    except Exception as error:  # noqa: BLE001 - 落盘失败要记下来
        record_error("保存读麦克风开关", error)
    if want:
        mic_listen.stop()
        mic_listen.start(mic_busy,
                         printer=lambda msg: log.warning(msg) if "失败" in msg else log.info(msg),
                         on_barge=on_barge)
        log.info("麦克风读取：开（已重新打开设备）")
    else:
        mic_listen.stop()
        log.info("麦克风读取：关（采集已停止）")
    return web.json_response({"ok": True, "on": MIC_ENABLED["on"]})


def _kill_port_listener(port: int) -> None:
    """杀掉在 port 上监听的那个进程。同步阻塞（net_connections 全表 + kill），由调用方扔线程。"""
    import psutil

    for conn in psutil.net_connections(kind="tcp"):
        if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN and conn.pid:
            psutil.Process(conn.pid).kill()


async def handle_tts_power(request):
    """控制台的「语音回复」开关：关就停语音合成服务，开就把它拉起来。

    冷启动要一两分钟，别把请求卡在那里等：立刻返回，后台线程继续探端口，
    真起来了再记一行「就绪」。控制台只读 tts_power.json，不依赖响应内容。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    want = bool(payload.get("on"))
    try:
        with open(os.path.join(HERE, "data", "tts_power.json"), "w", encoding="utf-8") as handle:  # noqa: ASYNC230 - 读写小配置文件，很快
            json.dump({"on": want}, handle)
    except OSError as error:
        # 以前这里静默吞掉：界面显示切成功，重启后却读回旧值
        record_error("语音合成开关落盘", error)
    if want:
        if not port_alive(9880):
            try:
                import tts_launch
                tts_launch.launch_tts_console()
                log.info("语音合成：启动中（窗口 语音合成9880）")
            except Exception as error:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
                record_error("语音合成启动", error)
        _watch_tts_ready()
        return web.json_response({"ok": True, "on": port_alive(9880), "starting": True})
    try:
        await asyncio.to_thread(_kill_port_listener, 9880)
    except Exception as error:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        record_error("语音合成停止", error)
    # 等旧监听真的释放：否则紧接着按「开」会把还没关掉的端口当成「已就绪」，
    # 结果服务是死的、日志却写「就绪」（2026-11-03 实测踩到）。
    for _ in range(40):
        if not port_alive(9880):
            break
        await asyncio.sleep(0.25)
    log.info("语音合成：关（服务已停）")
    return web.json_response({"ok": True, "on": port_alive(9880)})


async def handle_mic_state(request):
    """适配器上报「正在播语音」，麦克风据此闭嘴，避免识别到自己的声音。"""
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    speaking = bool(payload.get("speaking"))
    MIC_STATE["speaking"] = speaking
    MIC_STATE["at"] = time.time()
    if speaking:
        queue.duck_hold("voice")
    else:
        # 不看 TTS_ACTIVE：提前合成那条流可能还开着，但耳朵里已经没声音了。
        # 之前要等 TTS_ACTIVE 归零才恢复，一有预合成就永远等不到，音乐被压到 30 秒兜底。
        queue.duck_release("voice", delay=3.0)  # 句与句之间不要立刻抬回来，否则一段话里音乐上下抽
    return web.json_response({"ok": True})


async def handle_ambient(request):
    if request.method == "GET":
        return web.json_response(ambient.status())
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    result = ambient.apply(payload.get("enabled"), payload.get("playlist"), payload.get("mode"))
    return web.json_response(result)


async def handle_ambient_play(request):
    """选中一首歌就播它：先切歌单（可选）、把进度定位到这首，再立刻起播。

    控制台「列表」里点歌走这个口，不再走 /song/request 排队——
    参考成熟音乐软件，点一首就是马上播这首，播放列表还是这个歌单。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 请求体坏了也要回 JSON，不能挂住
        payload = {}
    info = ambient.play_from(song_id=str(payload.get("song_id") or ""),
                             index=int(payload.get("index") if payload.get("index") is not None else -1),
                             playlist=str(payload.get("playlist") or ""))
    if not info.get("ok"):
        return web.json_response({"ok": False, "error": info.get("error") or "这首歌没找到"})
    song = info.get("song") or {}
    loop = asyncio.get_running_loop()
    verdict = await loop.run_in_executor(
        None, queue.play_now, str(song.get("name") or ""), str(song.get("id") or ""))
    return web.json_response({"ok": bool(verdict.get("ok", True)),
                              "song": song, "index": info.get("index"),
                              "note": verdict.get("note") or verdict.get("error") or ""})


async def handle_ambient_songs(request):
    songs = [s if isinstance(s, dict) else {"id": "", "name": str(s)}
             for s in (ambient.STATE.get("songs") or [])]
    return web.json_response({"ok": True, "name": ambient.STATE.get("name") or "",
                              "songs": songs})


async def handle_ambient_playlists(request):
    return web.json_response(ambient.playlists())


async def handle_netease_login(request):
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 接口/落盘失败要记下来或回 JSON，不能挂住请求
        payload = {}
    return web.json_response(ambient.login(payload.get("cookie") or ""))


async def handle_netease_status(request):
    return web.json_response(ambient.login_status())


async def handle_netease_logout(request):
    """退出网易云登录（设置页「退出登录」走这里）。"""
    return web.json_response(ambient.logout())


async def handle_ambient_preview(request):
    return web.json_response(ambient.preview(request.query.get("playlist") or ""))


