"""中台自己那两套识别协议的离线校验：腾讯 TC3 签名、讯飞签名、wav→PCM。不联网。

跑法：
    python -X utf8 tests/test_asr_protocols.py

为什么不打真接口：这三家要真实密钥和配额，跑测试会把额度烧掉；这里只钉住「签名/拼装
这类最容易写错的纯逻辑」，真接口用一次性联调脚本验（见交接文档）。
"""
from __future__ import annotations

import base64
import os
import sys
import urllib.parse

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import numpy as np

import asr_upload

asr_upload._recognize_routed = lambda samples: None   # 只测老路径

FAILS: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  ✓ " if ok else "  ✗ ") + name + ("" if ok else f" → {detail}"))
    if not ok:
        FAILS.append(f"{name} → {detail}")


def case_tencent() -> None:
    print("[1] 腾讯 TC3-HMAC-SHA256 签名")
    payload = b'{"Action":"test"}'
    first = asr_upload._tencent_headers("AKIDTEST", "SECRETTEST", payload, now=1700000000)
    again = asr_upload._tencent_headers("AKIDTEST", "SECRETTEST", payload, now=1700000000)
    check("同样输入签名稳定", first["Authorization"] == again["Authorization"],
          f"{first['Authorization'][:40]} vs {again['Authorization'][:40]}")
    check("Authorization 前缀对",
          first["Authorization"].startswith("TC3-HMAC-SHA256 Credential=AKIDTEST/"),
          first["Authorization"][:60])
    check("日期段是 2023-11-14", "/2023-11-14/asr/tc3_request" in first["Authorization"],
          first["Authorization"][:80])
    check("SignedHeaders 只有 content-type;host",
          "SignedHeaders=content-type;host" in first["Authorization"], first["Authorization"][:80])
    check("动作/版本/地域对",
          first["X-TC-Action"] == "SentenceRecognition"
          and first["X-TC-Version"] == "2019-06-14"
          and first["X-TC-Region"] == "ap-shanghai", str(first))
    other = asr_upload._tencent_headers("AKIDTEST", "SECRETTEST", b'{"Action":"other"}',
                                        now=1700000000)
    check("换了 payload 签名要变", other["Authorization"] != first["Authorization"],
          "payload 变了签名没变，说明没参与计算")


def case_xunfei() -> None:
    print("[2] 讯飞 wss 签名")
    url = asr_upload._xunfei_auth_url("APIKEY", "APISECRET")
    check("地址对", url.startswith("wss://iat.cn-huabei-1.xf-yun.com/v1?"), url[:60])
    query = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    for part in ("host", "date", "authorization"):
        check(f"带 {part}", bool(query.get(part)), str(list(query)))
    if query.get("authorization"):
        origin = base64.b64decode(query["authorization"][0]).decode("utf-8")
        print("   authorization 解出来：", origin[:80], "…")
        check("里面是 api_key + hmac-sha256",
              'api_key="APIKEY"' in origin and 'algorithm="hmac-sha256"' in origin, origin[:60])
        check("headers 声明对", 'headers="host date request-line"' in origin, origin[:80])
    check("date 是 GMT 格式", "GMT" in (query.get("date") or [""])[0],
          str(query.get("date")))


def case_pcm() -> None:
    print("[3] wav → 裸 PCM（讯飞要 16k/16bit/单声道原始数据）")
    samples = np.zeros(1600, dtype=np.float32)
    wav = asr_upload._wav_bytes(samples)
    pcm = asr_upload._wav_pcm(wav)
    check("长度 = 采样数 × 2 字节", len(pcm) == 3200, str(len(pcm)))
    check("内容全是 0（喂的是静音）", set(pcm) == {0}, str(set(pcm))[:20])


def case_dispatch() -> None:
    print("[4] 分流：四家各走各的协议，别串门")
    hits: list[str] = []

    def fake(name: str):
        def _run(_conn, _wav):
            hits.append(name)
            return name
        return _run

    original = {name: getattr(asr_upload, name) for name in
                ("_recognize_mimo", "_recognize_doubao", "_recognize_tencent",
                 "_recognize_xunfei", "_recognize_openai", "_conn")}
    for name in ("_recognize_mimo", "_recognize_doubao", "_recognize_tencent",
                 "_recognize_xunfei", "_recognize_openai"):
        setattr(asr_upload, name, fake(name.replace("_recognize_", "")))
    try:
        for kind, expect in (("mimo_stt_api", "mimo"), ("doubao_asr_file", "doubao"),
                             ("tencent_asr_api3", "tencent"), ("xunfei_iat_ws", "xunfei"),
                             ("openai_stt", "openai")):
            asr_upload._conn = lambda k=kind: {"id": "x", "type": k, "key": "k"}
            hits.clear()
            asr_upload.recognize(np.zeros(160, dtype=np.float32))
            check(f"{kind} → {expect}", hits == [expect], str(hits))
    finally:
        for name, func in original.items():
            setattr(asr_upload, name, func)


def case_missing_key() -> None:
    print("[5] 缺密钥要给人话，不能抛底层异常")
    for name, func in (("腾讯", lambda: asr_upload._recognize_tencent({"key": "", "key2": ""}, b"RIFF")),
                       ("讯飞", lambda: asr_upload._recognize_xunfei({"key": "", "key2": "", "key3": ""}, b"RIFF")),
                       ("豆包", lambda: asr_upload._recognize_doubao({"key": ""}, b"RIFF"))):
        try:
            func()
        except RuntimeError as error:
            check(f"{name}：{str(error)[:20]}…", "缺" in str(error) or "API Key" in str(error),
                  str(error)[:60])
        except Exception as error:  # noqa: BLE001 - 不是 RuntimeError 就是没兜住
            check(f"{name} 抛了别的异常", False, f"{type(error).__name__}: {error}")
        else:
            check(f"{name} 缺密钥没报错", False, "没抛异常")


def case_selection() -> None:
    print("[6] 当前识别选择只有一条来源")
    from lib import settings

    real_get = settings.get
    real_stt_conn = asr_upload.llm_pick.stt_conn
    real_conn = asr_upload._conn
    real_keys = asr_upload._asr_keys
    real_cache = dict(asr_upload._CACHE)
    values = {"voice.asr_vendor": "", "voice.asr_service": "mimo_stt"}
    try:
        settings.get = lambda key, default=None: values.get(key, default)
        calls = []
        asr_upload.llm_pick.stt_conn = lambda provider="": calls.append(provider) or {"id": provider}
        asr_upload._CACHE.update({"conn": None, "at": 0.0})
        asr_upload._conn()
        check("跟随 AstrBot 时使用当前服务字段", calls == ["mimo_stt"], str(calls))

        values.update({"voice.asr_vendor": "xunfei", "voice.asr_mode": "stream",
                       "voice.asr_service": "xf_rtasr_llm"})
        asr_upload._asr_keys = lambda _vendor: {"app_id": "a", "api_key": "b", "api_secret": "c"}
        asr_upload._conn = dict
        check("显式厂商校验不读旧提供商", asr_upload.validate().get("ok") is True)
    finally:
        settings.get = real_get
        asr_upload.llm_pick.stt_conn = real_stt_conn
        asr_upload._conn = real_conn
        asr_upload._asr_keys = real_keys
        asr_upload._CACHE.clear()
        asr_upload._CACHE.update(real_cache)


def main() -> int:
    case_tencent()
    case_xunfei()
    case_pcm()
    case_dispatch()
    case_missing_key()
    case_selection()
    print()
    if FAILS:
        print(f"失败 {len(FAILS)} 项：")
        for item in FAILS:
            print(" -", item)
        return 1
    print("四家识别协议离线校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
