"""主动互动的模型连接契约：必须用当前选中的聊天模型，不碰固定智谱地址/密钥。

全部使用假 `llm_pick.chat_conn`、假 HTTP 和假 `vision_key`；不读真实配置、
不联网、不输出密钥。缺连接或请求失败必须返回空串，不能伪造成功。
"""
from __future__ import annotations

import contextlib
import json
import os
import sys
import time
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import viewer_engage as ve
from lib import llm_pick, settings, vision_key


class FakeResponse:
    def __init__(self, payload):
        self.payload = payload

    def read(self):
        return json.dumps(self.payload, ensure_ascii=False).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


def run_ask(*, conn, payload=None, url_error=None, chat_error=None,
            settings_error=None, provider="provider-custom"):
    """跑一次 `_ask`，返回结果、请求快照、连接选择记录和副作用记录。"""
    ve._STATE.update({"last_error": "", "count": 0, "last_text": "", "last_at": 0.0})
    picked = []
    vision_calls = []
    url_calls = []
    captured = {}

    def fake_chat_conn(provider_id):
        picked.append(provider_id)
        if chat_error is not None:
            raise chat_error
        return dict(conn or {})

    def fake_vision_key():
        vision_calls.append(True)
        return "sk-vision-fixed"

    def fake_get(key, default=None):
        if settings_error is not None:
            raise settings_error
        if key == "llm.chat_provider":
            return provider
        return default

    def fake_urlopen(request, timeout=30):
        url_calls.append(request.full_url)
        captured["url"] = request.full_url
        captured["headers"] = dict(request.header_items())
        captured["body"] = json.loads(request.data.decode("utf-8"))
        captured["timeout"] = timeout
        if url_error is not None:
            raise url_error
        return FakeResponse(payload if payload is not None else {
            "choices": [{"message": {"content": "模型回复"}}],
        })

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(llm_pick, "chat_conn", fake_chat_conn))
        stack.enter_context(mock.patch.object(vision_key, "zhipu_api_key", fake_vision_key))
        stack.enter_context(mock.patch.object(settings, "get", fake_get))
        stack.enter_context(mock.patch("urllib.request.urlopen", fake_urlopen))
        result = ve._ask("点名说一句")
    return result, captured, picked, vision_calls, url_calls


def case_uses_selected_chat_connection(failures):
    conn = {
        "base": "https://example.invalid/v1/",
        "key": "sk-custom",
        "model": "custom-model-x",
    }
    result, captured, picked, vision_calls, _urls = run_ask(conn=conn)
    if result != "模型回复":
        failures.append(f"正常回复应返回模型文本，实际 {result!r}")
    if picked != ["provider-custom"]:
        failures.append(f"没有用当前 llm.chat_provider 取连接：{picked}")
    if vision_calls:
        failures.append("仍然读取了 vision_key.zhipu_api_key")
    if captured.get("url") != "https://example.invalid/v1/chat/completions":
        failures.append(f"请求地址没有使用连接 base：{captured.get('url')!r}")
    if captured.get("headers", {}).get("Authorization") != "Bearer sk-custom":
        failures.append(f"请求没有使用连接 key：{captured.get('headers')}")
    if captured.get("body", {}).get("model") != "custom-model-x":
        failures.append(f"请求没有使用连接 model：{captured.get('body')}")
    messages = (captured.get("body") or {}).get("messages") or []
    if not messages or messages[0].get("content") != "点名说一句":
        failures.append(f"提示词没有进入请求：{messages}")


def case_missing_connection(failures):
    for conn in ({}, {"base": "https://example.invalid/v1", "key": "sk"},
                 {"base": "https://example.invalid/v1", "model": "m"},
                 {"key": "sk", "model": "m"}):
        result, _captured, _picked, vision_calls, urls = run_ask(conn=conn)
        if result != "":
            failures.append(f"连接不完整应返回空串：conn={conn} result={result!r}")
        if urls:
            failures.append(f"连接不完整仍发起 HTTP：conn={conn} urls={urls}")
        if vision_calls:
            failures.append(f"连接不完整仍读取 vision_key：conn={conn}")


def case_connection_resolution_error(failures):
    result, _captured, _picked, vision_calls, urls = run_ask(
        conn={}, chat_error=RuntimeError("no provider"))
    if result != "":
        failures.append(f"解析连接异常应返回空串，实际 {result!r}")
    if urls:
        failures.append(f"解析连接异常仍发起 HTTP：{urls}")
    if vision_calls:
        failures.append("解析连接异常仍读取 vision_key")


def case_settings_error(failures):
    result, _captured, _picked, vision_calls, urls = run_ask(
        conn={}, settings_error=RuntimeError("settings broken"))
    if result != "":
        failures.append(f"读设置异常应返回空串，实际 {result!r}")
    if urls:
        failures.append(f"读设置异常仍发起 HTTP：{urls}")
    if vision_calls:
        failures.append("读设置异常仍读取 vision_key")


def case_http_failure(failures):
    before = time.time()
    result, _captured, picked, vision_calls, urls = run_ask(
        conn={"base": "https://example.invalid/v1", "key": "sk-custom",
              "model": "custom-model-x"},
        url_error=OSError("network down"))
    state = ve.state()
    if result != "":
        failures.append(f"HTTP 失败应返回空串，实际 {result!r}")
    if picked != ["provider-custom"]:
        failures.append(f"HTTP 失败前没有按当前提供商取连接：{picked}")
    if not urls:
        failures.append("HTTP 失败用例没有发出请求，测试没有覆盖到失败路径")
    if vision_calls:
        failures.append("HTTP 失败仍读取 vision_key")
    if state.get("count"):
        failures.append(f"HTTP 失败被记成成功：count={state.get('count')}")
    if state.get("last_text"):
        failures.append(f"HTTP 失败写入了成功文本：{state.get('last_text')!r}")
    if not state.get("last_error"):
        failures.append("HTTP 失败没有留下诊断信息")
    if state.get("last_at"):
        failures.append(f"HTTP 失败更新了成功时间：{state.get('last_at')}")
    if state.get("last_at") and state["last_at"] < before:
        failures.append("last_at 不是本次失败前的值")


def case_empty_content(failures):
    result, _captured, _picked, vision_calls, _urls = run_ask(
        conn={"base": "https://example.invalid/v1", "key": "sk-custom",
              "model": "custom-model-x"},
        payload={"choices": [{"message": {"content": ""}}]})
    if result != "":
        failures.append(f"空模型内容应返回空串，实际 {result!r}")
    if vision_calls:
        failures.append("空模型内容仍读取 vision_key")
    if ve.state().get("count") or ve.state().get("last_text"):
        failures.append("空模型内容被记成成功")


def main() -> int:
    failures = []
    cases = [
        ("使用选中的聊天连接", case_uses_selected_chat_connection),
        ("缺连接不发请求", case_missing_connection),
        ("连接解析异常", case_connection_resolution_error),
        ("设置读取异常", case_settings_error),
        ("HTTP 失败不记成功", case_http_failure),
        ("空模型内容不记成功", case_empty_content),
    ]
    for name, case in cases:
        try:
            case(failures)
        except Exception as error:  # noqa: BLE001 - 单例异常继续跑
            failures.append(f"{name} 异常：{type(error).__name__}: {error}")
    if failures:
        print("失败：")
        for item in failures:
            print(" -", item)
        return 1
    print("PASS 主动互动模型连接：只用当前聊天连接，失败返回空且不记成功")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
