"""网易云登录态：全项目只留一个读取入口。

为什么要有这个文件：播放链路（song_bridge / resolver / queue_svc）以前各读各的，
`config.json` 里没有 `netease_cookie` 就拿空串，于是**匿名身份**去要 320k 直链，
大量歌返回 `url: null`，表现成「老是拿不到直链、重试 5 次跳过」——
2026-11-11 用户实装时踩到，实际登录态一直存在 `data/netease_login.json` 里。

优先级：
1. `data/config.json` 的 `netease_cookie`（老中间层配置，保留了兼容）；
2. `data/netease_login.json` 的 `cookie`（控制台「网易云登录」写的那份）。
两项都没有才返回空串。

格式统一成 `MUSIC_U=xxx`：调用方不要再自己拼前缀（以前会出现 `MUSIC_U=MUSIC_U=...`）。
"""
from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request

from lib import apppaths

DATA_DIR = os.path.join(apppaths.app_dir(), "data")
CONFIG_FILE = os.path.join(DATA_DIR, "config.json")
LOGIN_FILE = os.path.join(DATA_DIR, "netease_login.json")
DEFAULT_API = "http://127.0.0.1:3003"


def _read_json(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8-sig") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _normalize(value: str) -> str:
    """统一成 MUSIC_U=xxx；已经带前缀的原样返回，别拼第二次。"""
    text = str(value or "").strip()
    if not text:
        return ""
    if "MUSIC_U=" in text:
        return text
    if "=" not in text:
        return "MUSIC_U=" + text
    return text


def cookie() -> str:
    """当前可用的 cookie（`MUSIC_U=...`），没有登录态就空串。"""
    from_config = _normalize(str(_read_json(CONFIG_FILE).get("netease_cookie") or ""))
    if from_config:
        return from_config
    return _normalize(str(_read_json(LOGIN_FILE).get("cookie") or ""))


def nickname() -> str:
    return str(_read_json(LOGIN_FILE).get("nickname") or "")


def api_base() -> str:
    try:
        import config as hub_config

        return str(hub_config.load().get("netease_api") or DEFAULT_API).rstrip("/")
    except Exception:  # noqa: BLE001 - 读不到就用默认端口
        return DEFAULT_API


def logged_in(timeout: float = 2.0) -> bool | None:
    """问一次网易云接口当前登录态（把 cookie 当参数带过去）。

    接口服务本身是无状态的：不带 cookie 问 `/login/status` 永远返回未登录，
    所以这里必须把 cookie 拼进查询串，否则会把「有登录态」误判成「过期」。

    True 已登录 / False 明确没登录（或压根没 cookie）/ None 问不到。
    """
    token = cookie()
    if not token:
        return False
    url = f"{api_base()}/login/status?cookie={urllib.parse.quote(token)}"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "ignore") or "{}")
    except Exception:  # noqa: BLE001 - 接口不通不算「没登录」
        return None
    if not isinstance(data, dict):
        return None
    account = (data.get("data") or {}).get("account") if isinstance(data.get("data"), dict) else None
    if account is None:
        account = data.get("account")
    return bool(account)
