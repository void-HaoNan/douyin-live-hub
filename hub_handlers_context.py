"""中台的「现场汇总」接口：GET /context/live。

插件（以及以后别的适配器）只调这一个接口，就知道「现在直播间是什么样」：
最近弹幕、主播最后一句、屏幕描述、电脑声音，已经过窗口 / 去重 / 预算 / 相关性处理。
规则、窗口、预算都在 live_context 里，这里只负责把结果原样给出去，不重复判断。

配置了模型时，屏幕和电脑声音的相关性由后台线程判（首次可能还是规则结论，
sources 字段写明了这一轮是 model 还是 rule）。
"""
from __future__ import annotations

import json

from aiohttp import web

import live_context
from hub_state import log, record_error


async def handle_context_note(request):
    """插件把「谁回了谁」写进对话总线，另一条链路（直连/AstrBot）就能读到。

    语音直连、弹幕回复各自记一条，两边的上下文才能对上。
    """
    try:
        payload = await request.json(loads=json.loads)
    except Exception:  # noqa: BLE001 - 请求体坏了也要回 JSON
        payload = {}
    kind = str(payload.get("kind") or "reply")
    if kind not in ("reply", "mic", "system", "danmaku"):
        kind = "reply"
    live_context.note(kind, str(payload.get("who") or ""),
                      str(payload.get("text") or ""),
                      str(payload.get("reply_to") or ""))
    return web.json_response({"ok": True})


async def handle_context_live(request):
    # view=live（观众那条会话，摘要里不放弹幕）/ view=mic（主播那条会话，摘要带弹幕）
    view = str(request.query.get("view") or "live").strip().lower()
    try:
        return web.json_response(live_context.build(view="mic" if view == "mic" else "live"))
    except Exception as error:  # noqa: BLE001 - 接口出错要回 JSON，不能把请求挂住
        record_error("现场汇总", error)
        log.warning("现场汇总生成失败：%s", str(error)[:100])
        return web.json_response({"ok": False, "error": str(error)[:120]}, status=500)
